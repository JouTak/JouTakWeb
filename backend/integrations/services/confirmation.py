import json
from datetime import datetime
from uuid import UUID

from accounts.api.errors import raise_structured_error
from allauth.socialaccount.models import SocialAccount
from cryptography.fernet import InvalidToken
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.http import HttpRequest
from django.utils import timezone

from integrations.models import ExternalAccountSnapshot, ExternalLinkAttempt
from integrations.services import link_attempts as links
from integrations.services.encryption import integration_cipher
from integrations.services.groups import replace_groups
from integrations.services.oidc import cookie_for_digest


def _conflict():
    raise_structured_error(
        409, detail="Link state changed", error_code="link_conflict"
    )


def _binding(request: HttpRequest, attempt_id: UUID):
    digest = (
        ExternalLinkAttempt.objects.filter(
            pk=attempt_id, user=request.auth, provider="nextcloud"
        )
        .values_list("state_digest", flat=True)
        .first()
    )
    if not digest:
        raise links.InvalidLinkAttemptError
    name = cookie_for_digest(digest)
    return name, {
        "attempt_id": attempt_id,
        "user": request.auth,
        "session_token": request.headers["X-Session-Token"],
        "browser_token": request.COOKIES.get(name, ""),
    }


def _result(attempt):
    if not settings.NEXTCLOUD_LINK_ENABLED:
        raise_structured_error(
            503,
            detail="Integration unavailable",
            error_code="integration_unavailable",
        )
    if not attempt.encrypted_result:
        raise links.InvalidLinkAttemptError
    try:
        data = json.loads(
            integration_cipher().decrypt(bytes(attempt.encrypted_result))
        )
        if (
            data["attempt_id"] != str(attempt.pk)
            or datetime.fromisoformat(data["expires_at"]) <= timezone.now()
        ):
            raise links.InvalidLinkAttemptError
    except KeyError, TypeError, ValueError, InvalidToken:
        raise links.InvalidLinkAttemptError from None
    return data


def preview(request: HttpRequest, attempt_id: UUID):
    _, binding = _binding(request, attempt_id)
    with links.pending_attempt(**binding) as attempt:
        data = _result(attempt)
        return {
            "operation": attempt.operation,
            "sub": data["sub"],
            "username": data.get("preferred_username"),
            "name": data.get("name"),
            "groups": data["groups"],
            "expires_at": attempt.expires_at,
            "previous_sub": data["previous_account"][1]
            if data["previous_account"]
            else None,
        }


def cancel(request: HttpRequest, attempt_id: UUID):
    name, binding = _binding(request, attempt_id)
    links.cancel_attempt(**binding)
    return name


def confirm(request: HttpRequest, attempt_id: UUID):
    name, binding = _binding(request, attempt_id)
    with transaction.atomic():
        # Serialize even the first link, when no SocialAccount exists yet.
        user = (
            get_user_model()
            .objects.select_for_update()
            .get(pk=request.auth.pk)
        )
        with links.confirm_attempt(**binding) as attempt:
            _persist(user, attempt, _result(attempt))
    return name


def _persist(user, attempt, data):
    accounts = SocialAccount.objects.filter(provider="nextcloud")
    old = accounts.select_for_update().filter(user=user).first()
    previous = data.pop("previous_account")
    if attempt.operation == links.Operation.REPLACE:
        if not old or previous != [old.pk, old.uid]:
            _conflict()
    elif old or previous is not None:
        _conflict()
    if accounts.filter(uid=data["sub"]).exists():
        _conflict()
    if old:
        old.delete()
    try:
        with transaction.atomic():
            account = accounts.create(
                user=user, provider="nextcloud", uid=data["sub"]
            )
    except IntegrityError:
        # The other user may have committed after our uniqueness check.
        if (
            accounts.filter(uid=data["sub"]).exists()
            or accounts.filter(user=user).exists()
        ):
            _conflict()
        raise
    data.pop("attempt_id")
    data["account_id"] = account.pk
    snapshot = ExternalAccountSnapshot.objects.create(
        account=account,
        encrypted_data=integration_cipher().encrypt(json.dumps(data).encode()),
        synced_at=datetime.fromisoformat(data["issued_at"]),
    )
    replace_groups(snapshot, data["groups"])
