import json
from urllib.parse import urlsplit

from accounts.api.errors import raise_structured_error
from allauth.socialaccount.models import SocialAccount
from cryptography.fernet import InvalidToken
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from featureflags.models import FeatureGroup
from ninja.errors import HttpError

from integrations.models import ExternalAccountSnapshot, ExternalLinkAttempt
from integrations.services.encryption import integration_cipher
from integrations.services.groups import GROUP_TTL, mapped_group_ids
from integrations.services.link_attempts import (
    InvalidLinkAttemptError,
    check_session,
)
from integrations.services.revocation import enqueue_revocation


def _authorize(request):
    try:
        check_session(request.auth.pk, request.headers["X-Session-Token"])
    except InvalidLinkAttemptError:
        raise_structured_error(
            401, detail="Invalid session", error_code="invalid_session"
        )


def _avatar(value):
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    if (
        url.scheme == "https"
        and url.netloc == "cloud.joutak.ru"
        and not url.query
        and not url.fragment
    ):
        return value
    return None


def account_info(request):
    _authorize(request)
    account = (
        SocialAccount.objects.select_related("integration_snapshot")
        .filter(user=request.auth, provider="nextcloud")
        .first()
    )
    if not account:
        return {"linked": False, "status": "unlinked"}
    result = {
        "linked": True,
        "account_id": account.pk,
        "sub": account.uid,
        "status": "unavailable",
    }
    snapshot = getattr(account, "integration_snapshot", None)
    if not snapshot or snapshot.authorization_required:
        result["status"] = "authorization_required"
        return result
    result["sync_delayed"] = bool(snapshot.sync_failures)
    deadline = snapshot.synced_at + GROUP_TTL
    result.update(synced_at=snapshot.synced_at, groups_expires_at=deadline)
    try:
        data = json.loads(
            integration_cipher().decrypt(bytes(snapshot.encrypted_data))
        )
        if data["account_id"] != account.pk or data["sub"] != account.uid:
            return result
        fresh = timezone.now() < deadline
        result.update(
            username=data.get("preferred_username"),
            name=data.get("name"),
            avatar_url=_avatar(data.get("picture")),
            groups=data["groups"] if fresh else None,
            feature_groups=list(
                FeatureGroup.objects.filter(
                    pk__in=mapped_group_ids(
                        request.auth.pk, snapshot_id=snapshot.pk
                    )
                ).values("slug", "name")
            )
            if fresh
            else None,
            status="fresh" if fresh else "stale",
        )
    except InvalidToken, ValueError, KeyError, TypeError, HttpError:
        return result
    return result


@transaction.atomic
def unlink(request, account_id):
    user = get_user_model().objects.select_for_update().get(pk=request.auth.pk)
    _authorize(request)
    attempts = list(
        ExternalLinkAttempt.objects.select_for_update().filter(
            user=user,
            provider="nextcloud",
            status__in=["pending", "processing", "awaiting_confirmation"],
        )
    )
    account = (
        SocialAccount.objects.select_for_update()
        .filter(user=user, provider="nextcloud")
        .first()
    )
    if not account:
        return "unlinked"
    if account.pk != account_id:
        raise_structured_error(
            409, detail="Link state changed", error_code="link_conflict"
        )
    for attempt in attempts:
        enqueue_revocation(attempt.encrypted_result)
    ExternalLinkAttempt.objects.filter(pk__in=[a.pk for a in attempts]).update(
        status="cancelled", encrypted_result=None, encrypted_oidc_context=None
    )
    # Lock the latest credentials before cascading into the outbox signal.
    snapshot = (
        ExternalAccountSnapshot.objects.select_for_update()
        .filter(account=account)
        .first()
    )
    account.delete()
    return (
        "queued" if snapshot and snapshot.encrypted_data else "no_credentials"
    )
