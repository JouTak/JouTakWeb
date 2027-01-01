"""Short conditional writes around Nextcloud I/O, scoped to one lease."""

import json
import logging
from datetime import datetime, timedelta
from uuid import uuid4

import requests
from allauth.socialaccount.adapter import get_adapter
from cryptography.fernet import InvalidToken
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from ninja.errors import HttpError

from integrations.models import ExternalAccountSnapshot
from integrations.nextcloud import (
    NEXTCLOUD_ISSUER,
    InvalidOIDCResponseError,
    verified_profile,
)
from integrations.services.encryption import integration_cipher
from integrations.services.groups import replace_groups
from integrations.services.revocation import enqueue_revocation

logger = logging.getLogger(__name__)
INTERVAL = timedelta(minutes=10)
# Longer than the Django Q worker's 60 second hard timeout.
LEASE = timedelta(minutes=2)
BASE = f"{NEXTCLOUD_ISSUER}/apps/oidc"


class GrantRejectedError(Exception):
    """The token endpoint explicitly rejected the grant."""


def enabled():
    return bool(
        settings.NEXTCLOUD_LINK_ENABLED
        and settings.NEXTCLOUD_CLIENT_ID.strip()
        and settings.NEXTCLOUD_CLIENT_SECRET.strip()
        and settings.INTEGRATIONS_ENCRYPTION_KEY
    )


def due(now):
    return ExternalAccountSnapshot.objects.filter(
        Q(sync_after__isnull=True) | Q(sync_after__lte=now),
        authorization_required=False,
        synced_at__lte=now - INTERVAL,
    )


def _request(method, endpoint, **kwargs):
    with get_adapter().get_requests_session() as session:
        return session.request(
            method,
            f"{BASE}/{endpoint}",
            timeout=(3, 8),
            allow_redirects=False,
            **kwargs,
        )


def _json(response):
    if response.status_code != 200:
        raise InvalidOIDCResponseError
    data = response.json()
    if not isinstance(data, dict) or "error" in data:
        raise InvalidOIDCResponseError
    return data


def _refresh(data):
    issued = timezone.now()
    response = _request(
        "POST",
        "token",
        auth=(settings.NEXTCLOUD_CLIENT_ID, settings.NEXTCLOUD_CLIENT_SECRET),
        data={
            "grant_type": "refresh_token",
            "refresh_token": data["refresh_token"],
        },
    )
    if response.status_code == 400:
        body = response.json()
        if isinstance(body, dict) and body.get("error") == "invalid_grant":
            raise GrantRejectedError
    body = _json(response)
    access = body["access_token"]
    # RFC 6749 §6: a replacement is optional. Never retain the previous
    # refresh token when the provider supplies a new one.
    refresh = body.get("refresh_token", data["refresh_token"])
    lifetime = int(body["expires_in"])
    if (
        not all(isinstance(t, str) and t.strip() for t in (access, refresh))
        or str(body.get("token_type")).lower() != "bearer"
        or lifetime <= 0
    ):
        raise InvalidOIDCResponseError
    data.update(
        access_token=access,
        refresh_token=refresh,
        issued_at=issued.isoformat(),
        expires_at=(issued + timedelta(seconds=lifetime)).isoformat(),
    )


def _userinfo(data):
    return _request(
        "GET",
        "userinfo",
        headers={"Authorization": "Bearer " + data["access_token"]},
    )


def _sync(snapshot, owned):
    cipher = integration_cipher()
    data = json.loads(cipher.decrypt(bytes(snapshot.encrypted_data)))
    if (
        data["account_id"] != snapshot.account_id
        or data["sub"] != snapshot.account.uid
    ):
        raise InvalidOIDCResponseError
    expires = datetime.fromisoformat(data["expires_at"])
    response = None
    if expires > timezone.now() + timedelta(seconds=30):
        response = _userinfo(data)
    if response is None or response.status_code == 401:
        if not owned.exists():
            return
        _refresh(data)
        encrypted = cipher.encrypt(json.dumps(data).encode())
        # Commit the rotated pair before another network call. Keep the
        # previous profile's synced_at until UserInfo actually succeeds.
        if not owned.update(encrypted_data=encrypted):
            # Unlinked or reconnected while Cloud was responding.
            if not ExternalAccountSnapshot.objects.filter(
                pk=snapshot.pk
            ).exists():
                enqueue_revocation(encrypted)
            return
        response = _userinfo(data)
    profile = verified_profile(_json(response), snapshot.account.uid)
    for key in ("preferred_username", "name", "picture"):
        data.pop(key, None)
    data.update(profile)
    with transaction.atomic():
        if owned.update(
            encrypted_data=cipher.encrypt(json.dumps(data).encode()),
            synced_at=timezone.now(),
            sync_owner=None,
            sync_after=None,
            sync_failures=0,
        ):
            replace_groups(snapshot, profile["groups"])


def sync_nextcloud(snapshot_id: int, ticket: str):
    if not enabled():
        return
    owner = uuid4()
    now = timezone.now()
    row = ExternalAccountSnapshot.objects.filter(
        pk=snapshot_id, authorization_required=False
    )
    # Consume this ticket exactly once, including duplicate broker deliveries.
    if not row.filter(sync_owner=ticket, sync_after__gt=now).update(
        sync_owner=owner, sync_after=now + LEASE
    ):
        return
    owned = row.filter(sync_owner=owner)
    snapshot = (
        owned.select_related("account")
        .filter(account__provider="nextcloud")
        .first()
    )
    if not snapshot:
        return
    try:
        _sync(snapshot, owned)
    except GrantRejectedError:
        # Keep the SocialAccount for a same-sub reconnect; drop all secrets.
        with transaction.atomic():
            if owned.update(
                authorization_required=True,
                encrypted_data=b"",
                sync_owner=None,
                sync_after=None,
                sync_failures=0,
            ):
                snapshot.groups.clear()
    except (
        InvalidToken,
        HttpError,
        requests.RequestException,
        KeyError,
        ValueError,
        TypeError,
        OverflowError,
    ):
        failures = snapshot.sync_failures + 1
        delay = min(10, 2 ** min(failures - 1, 4))
        owned.update(
            sync_failures=failures,
            sync_owner=None,
            sync_after=timezone.now() + timedelta(minutes=delay),
        )
        logger.warning("nextcloud.sync.deferred")
