"""Complete the provider round trip without starting a Django login."""

import json
import re
from datetime import timedelta

import jwt
import requests
from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.models import SocialAccount
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone

from integrations.models import ExternalAccountSnapshot, ExternalLinkAttempt
from integrations.nextcloud import (
    NEXTCLOUD_ISSUER,
    InvalidOIDCResponseError,
    verified_profile,
)
from integrations.services import link_attempts as links
from integrations.services.encryption import integration_cipher
from integrations.services.groups import replace_groups
from integrations.services.id_tokens import (
    verify_id_token,
)
from integrations.services.oidc import (
    browser_cookie_name,
    nextcloud_provider,
)

OIDC_BASE = f"{NEXTCLOUD_ISSUER}/apps/oidc"


def _text(data: dict, field: str) -> str:
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise InvalidOIDCResponseError
    return value


def _fetch(method: str, endpoint: str, **kwargs) -> dict:
    # A redirect must never forward the authorization code or credentials.
    with get_adapter().get_requests_session() as session:
        response = session.request(
            method,
            f"{OIDC_BASE}/{endpoint}",
            allow_redirects=False,
            timeout=(3, 8),
            **kwargs,
        )
        if response.status_code != 200:
            raise InvalidOIDCResponseError
        data = response.json()
    if not isinstance(data, dict) or "error" in data:
        raise InvalidOIDCResponseError
    return data


def _verified_result(provider, code: str, context: dict) -> dict:
    app = provider.app
    issued = timezone.now()
    tokens = _fetch(
        "POST",
        "token",
        auth=(app.client_id, app.secret),
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": settings.NEXTCLOUD_REDIRECT_URI,
            "code_verifier": _text(context, "code_verifier"),
        },
    )
    access = _text(tokens, "access_token")
    refresh = _text(tokens, "refresh_token")
    encoded = _text(tokens, "id_token")
    lifetime = int(tokens["expires_in"])
    if lifetime <= 0 or _text(tokens, "token_type").lower() != "bearer":
        raise InvalidOIDCResponseError
    sub = verify_id_token(
        encoded,
        jwks=_fetch("GET", "jwks"),
        nonce=_text(context, "nonce"),
        access_token=access,
    )
    info = _fetch(
        "GET", "userinfo", headers={"Authorization": f"Bearer {access}"}
    )
    return {
        **verified_profile(info, sub),
        "access_token": access,
        "refresh_token": refresh,
        "issued_at": issued.isoformat(),
        "expires_at": (issued + timedelta(seconds=lifetime)).isoformat(),
    }


@transaction.atomic
def _store(
    attempt: ExternalLinkAttempt,
    browser: str,
    cipher: Fernet,
    previous,
    result: dict,
) -> None:
    sub = result["sub"]
    binding = {"attempt_id": attempt.pk, "browser_token": browser}
    if attempt.operation == links.Operation.RECONNECT:
        with links.reconnect_attempt(**binding, verified_sub=sub) as account:
            if previous != [account.pk, account.uid]:
                raise InvalidOIDCResponseError
            result["account_id"] = account.pk
            snapshot, _ = ExternalAccountSnapshot.objects.update_or_create(
                account=account,
                defaults={
                    "encrypted_data": cipher.encrypt(
                        json.dumps(result).encode()
                    ),
                    "synced_at": timezone.now(),
                    "sync_owner": None,
                    "sync_after": None,
                    "sync_failures": 0,
                    "authorization_required": False,
                },
            )
            replace_groups(snapshot, result["groups"])
        return
    accounts = SocialAccount.objects.filter(provider=attempt.provider)
    if accounts.filter(uid=sub).exists():
        raise InvalidOIDCResponseError
    current = list(
        accounts.filter(user_id=attempt.user_id).values_list("pk", "uid")[:2]
    )
    if [list(row) for row in current] != (
        [] if previous is None else [previous]
    ):
        raise InvalidOIDCResponseError
    result.update(attempt_id=str(attempt.pk), previous_account=previous)
    links.await_confirmation(
        **binding, encrypted_result=cipher.encrypt(json.dumps(result).encode())
    )


def process_callback(request: HttpRequest) -> ExternalLinkAttempt:
    params = request.GET
    state = params.get("state", "")
    if len(params.getlist("state")) != 1 or not re.fullmatch(
        r"[\w-]{43}", state, re.ASCII
    ):
        raise links.InvalidLinkAttemptError
    if any(len(params.getlist(k)) > 1 for k in ("code", "error", "iss")):
        raise links.InvalidLinkAttemptError
    if params.get("iss", NEXTCLOUD_ISSUER) != NEXTCLOUD_ISSUER:
        raise links.InvalidLinkAttemptError
    provider = nextcloud_provider(request)
    cipher = integration_cipher()
    browser = request.COOKIES.get(browser_cookie_name(state), "")
    attempt = links.claim_callback(
        provider=provider.sub_id, state=state, browser_token=browser
    )
    if params.get("error") == "access_denied" and not params.get("code"):
        links.fail_attempt(attempt_id=attempt.pk, denied=True)
        raise links.InvalidLinkAttemptError
    try:
        code = params.get("code", "")
        if "error" in params or not code.strip() or len(code) > 4096:
            raise InvalidOIDCResponseError
        context = json.loads(
            cipher.decrypt(bytes(attempt.encrypted_oidc_context))
        )
        if not isinstance(context, dict) or context.get("attempt_id") != str(
            attempt.pk
        ):
            raise InvalidOIDCResponseError
        result = _verified_result(provider, code, context)
        _store(attempt, browser, cipher, context["previous_account"], result)
    except (
        InvalidToken,
        jwt.PyJWTError,
        requests.RequestException,
        ValueError,
        TypeError,
        KeyError,
        OverflowError,
        links.InvalidLinkAttemptError,
    ):
        links.fail_attempt(attempt_id=attempt.pk)
        raise links.InvalidLinkAttemptError from None
    attempt.encrypted_oidc_context = None
    return attempt
