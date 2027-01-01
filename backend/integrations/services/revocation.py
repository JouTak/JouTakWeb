"""Nextcloud RFC 7009 outbox. Never put credentials in broker messages."""

import json
import logging
from datetime import timedelta

import requests
from allauth.socialaccount.adapter import get_adapter
from cryptography.fernet import InvalidToken
from django.conf import settings
from django.utils import timezone
from django.utils.http import parse_http_date_safe
from ninja.errors import HttpError

from integrations.models import PendingRevocation
from integrations.nextcloud import NEXTCLOUD_ISSUER
from integrations.services.encryption import integration_cipher

logger = logging.getLogger(__name__)
TOKEN_TYPES = ("refresh_token", "access_token")


def _read(encrypted):
    cipher = integration_cipher()
    data = json.loads(cipher.decrypt(bytes(encrypted)))
    if not isinstance(data, dict):
        raise ValueError
    return {
        k: data[k]
        for k in TOKEN_TYPES
        if isinstance(data.get(k), str) and data[k]
    }


def enqueue_revocation(encrypted):
    if not encrypted:
        return
    try:
        tokens = _read(encrypted)
        if not tokens:
            return
        encrypted = integration_cipher().encrypt(json.dumps(tokens).encode())
    except InvalidToken, ValueError, HttpError:
        # Key temporarily unavailable. Leave the original ciphertext sealed.
        logger.warning("nextcloud.revocation.deferred_decryption")
    PendingRevocation.objects.create(
        encrypted_tokens=encrypted,
        expires_at=timezone.now() + timedelta(hours=24),
    )


def _revoke(kind, token):
    with get_adapter().get_requests_session() as session:
        response = session.post(
            f"{NEXTCLOUD_ISSUER}/apps/oidc/revoke",
            auth=(
                settings.NEXTCLOUD_CLIENT_ID,
                settings.NEXTCLOUD_CLIENT_SECRET,
            ),
            data={"token": token, "token_type_hint": kind},
            timeout=(3, 5),
            allow_redirects=False,
        )
    delay = 0
    retry_after = response.headers.get("Retry-After")
    if isinstance(retry_after, str) and response.status_code in (429, 503):
        if retry_after.isdecimal() and len(retry_after) <= 10:
            delay = int(retry_after)
        elif timestamp := parse_http_date_safe(retry_after):
            delay = max(0, timestamp - timezone.now().timestamp())
    return response.status_code == 200, min(delay, 86400)


def deliver(job_id):
    now = timezone.now()
    due = PendingRevocation.objects.filter(
        pk=job_id, next_try__lte=now, expires_at__gt=now
    )
    job = due.first()
    if not job:
        return
    # Atomic claim with a lease. A dead worker cannot strand a job.
    attempt = job.attempts + 1
    if not due.filter(attempts=job.attempts).update(
        attempts=attempt, next_try=now + timedelta(minutes=2)
    ):
        return
    owned = PendingRevocation.objects.filter(pk=job_id, attempts=attempt)
    retry_delay = 0
    try:
        if (
            not settings.NEXTCLOUD_CLIENT_ID
            or not settings.NEXTCLOUD_CLIENT_SECRET
        ):
            raise ValueError
        remaining = _read(job.encrypted_tokens)
        for kind, token in list(remaining.items()):
            try:
                success, delay = _revoke(kind, token)
                retry_delay = max(retry_delay, delay)
                if success:
                    del remaining[kind]
            except requests.RequestException:
                continue
        if not remaining:
            owned.delete()
            return
        job.encrypted_tokens = integration_cipher().encrypt(
            json.dumps(remaining).encode()
        )
    except InvalidToken, ValueError, HttpError:
        logger.warning("nextcloud.revocation.credentials_unavailable")
    minutes = min(60, 2 ** min(attempt - 1, 6))
    owned.update(
        encrypted_tokens=job.encrypted_tokens,
        next_try=timezone.now()
        + timedelta(seconds=max(60 * minutes, retry_delay)),
    )
    logger.warning("nextcloud.revocation.retry", extra={"attempt": attempt})
