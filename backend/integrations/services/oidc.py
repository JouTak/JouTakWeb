"""Start a connect-only Nextcloud flow without registering a login provider."""

import json
import secrets
from dataclasses import dataclass, field

from accounts.api.errors import raise_structured_error
from allauth.socialaccount.models import SocialAccount, SocialApp
from allauth.socialaccount.providers.oauth2.client import OAuth2Client
from allauth.socialaccount.providers.openid_connect.provider import (
    OpenIDConnectProvider,
)
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone

from integrations.models import ExternalLinkAttempt, link_digest
from integrations.nextcloud import NEXTCLOUD_ISSUER, nextcloud_oidc_app
from integrations.services.encryption import (
    integration_cipher,
)
from integrations.services.link_attempts import Operation, start_attempt

CALLBACK_PATH = "/accounts/oidc/nextcloud/login/callback/"
MAX_ACTIVE_ATTEMPTS = 10


@dataclass(frozen=True)
class LinkStart:
    authorization_url: str = field(repr=False)
    cookie_name: str
    browser_token: str = field(repr=False)


def browser_cookie_name(state: str) -> str:
    return cookie_for_digest(link_digest("state", state))


def cookie_for_digest(digest: str) -> str:
    return "__Host-joutak-link-" + digest


def nextcloud_provider(request: HttpRequest) -> OpenIDConnectProvider:
    callback = settings.NEXTCLOUD_REDIRECT_URI
    if not (
        settings.NEXTCLOUD_LINK_ENABLED
        and settings.NEXTCLOUD_CLIENT_ID.strip()
        and settings.NEXTCLOUD_CLIENT_SECRET.strip()
        and request.is_secure()
        and callback == f"https://{request.get_host()}{CALLBACK_PATH}"
    ):
        raise_structured_error(
            503,
            detail="Integration unavailable",
            error_code="integration_unavailable",
        )
    app = SocialApp(
        provider="openid_connect",
        **nextcloud_oidc_app(
            client_id=settings.NEXTCLOUD_CLIENT_ID,
            secret=settings.NEXTCLOUD_CLIENT_SECRET,
        ),
    )
    return OpenIDConnectProvider(request, app=app)


@transaction.atomic
def start_nextcloud(request: HttpRequest, operation: Operation) -> LinkStart:
    provider = nextcloud_provider(request)
    cipher = integration_cipher()
    # Serialize starts for this user, including when no attempt exists yet.
    user = get_user_model().objects.select_for_update().get(pk=request.auth.pk)
    accounts = list(
        SocialAccount.objects.filter(
            user=user, provider=provider.sub_id
        ).values_list("pk", "uid")[:2]
    )
    if len(accounts) != (0 if operation == Operation.CONNECT else 1):
        raise_structured_error(
            409, detail="Link state changed", error_code="link_conflict"
        )
    if (
        ExternalLinkAttempt.objects.filter(
            user=user, provider=provider.sub_id, expires_at__gt=timezone.now()
        ).count()
        >= MAX_ACTIVE_ATTEMPTS
    ):
        raise_structured_error(
            429,
            detail="Too many link attempts",
            error_code="link_attempt_limit",
        )

    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    pkce = provider.get_pkce_params()
    verifier = pkce.pop("code_verifier")
    attempt, browser_token = start_attempt(
        user=user,
        provider=provider.sub_id,
        operation=operation,
        session_token=request.headers["X-Session-Token"],
        state=state,
    )
    context = {
        "attempt_id": str(attempt.pk),
        "previous_account": accounts[0] if accounts else None,
        "nonce": nonce,
        "code_verifier": verifier,
    }
    attempt.encrypted_oidc_context = cipher.encrypt(
        json.dumps(context).encode()
    )
    attempt.save(update_fields=["encrypted_oidc_context"])

    # Use the pinned Cloud endpoints. No outbound I/O under the user lock.
    client = OAuth2Client(
        request,
        provider.app.client_id,
        provider.app.secret,
        "POST",
        f"{NEXTCLOUD_ISSUER}/apps/oidc/token",
        settings.NEXTCLOUD_REDIRECT_URI,
        basic_auth=provider.token_auth_method == "client_secret_basic",
    )
    client.state = state
    url = client.get_redirect_url(
        f"{NEXTCLOUD_ISSUER}/apps/oidc/authorize",
        provider.get_scope(),
        {"nonce": nonce, **pkce},
    )
    return LinkStart(url, browser_cookie_name(state), browser_token)
