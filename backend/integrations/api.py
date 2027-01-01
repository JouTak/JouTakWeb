from datetime import datetime
from typing import Literal
from uuid import UUID

from accounts.api.errors import raise_structured_error
from accounts.transport.schemas import ErrorOut, OkOut
from allauth.headless.contrib.ninja.security import x_session_token_auth
from django.http import HttpRequest, HttpResponse
from ninja import Router, Schema
from pydantic import ConfigDict, PositiveInt

from integrations.models import LINK_ATTEMPT_TTL
from integrations.services import accounts, confirmation
from integrations.services.link_attempts import (
    InvalidLinkAttemptError,
    Operation,
)
from integrations.services.oidc import start_nextcloud

integrations_router = Router(
    tags=["Integrations"], auth=[x_session_token_auth]
)


class NextcloudStartIn(Schema):
    model_config = ConfigDict(extra="forbid")
    operation: Operation


class NextcloudStartOut(Schema):
    authorization_url: str


@integrations_router.post(
    "/nextcloud/start",
    operation_id="nextcloud_link_start",
    response={
        200: NextcloudStartOut,
        401: ErrorOut,
        409: ErrorOut,
        422: ErrorOut,
        429: ErrorOut,
        503: ErrorOut,
    },
)
def nextcloud_start(
    request: HttpRequest, response: HttpResponse, payload: NextcloudStartIn
) -> NextcloudStartOut:
    try:
        result = start_nextcloud(request, payload.operation)
    except InvalidLinkAttemptError:
        raise_structured_error(
            401, detail="Invalid session", error_code="invalid_session"
        )
    response.set_cookie(
        result.cookie_name,
        result.browser_token,
        max_age=int(LINK_ATTEMPT_TTL.total_seconds()),
        secure=True,
        httponly=True,
        samesite="Lax",
        path="/",
    )
    response["Cache-Control"] = "no-store"
    return NextcloudStartOut(authorization_url=result.authorization_url)


class NextcloudAttemptIn(Schema):
    model_config = ConfigDict(extra="forbid")
    attempt_id: UUID


class NextcloudPreviewOut(Schema):
    operation: Operation
    sub: str
    previous_sub: str | None
    username: str | None
    name: str | None
    groups: list[str]
    expires_at: datetime


ATTEMPT_ERRORS = {
    401: ErrorOut,
    404: ErrorOut,
    409: ErrorOut,
    422: ErrorOut,
    503: ErrorOut,
}


def _run(action, request, response, payload):
    response["Cache-Control"] = "no-store"
    try:
        return action(request, payload.attempt_id)
    except InvalidLinkAttemptError:
        raise_structured_error(
            404,
            detail="Link attempt unavailable",
            error_code="link_unavailable",
        )


@integrations_router.post(
    "/nextcloud/preview",
    operation_id="nextcloud_link_preview",
    response={200: NextcloudPreviewOut, **ATTEMPT_ERRORS},
)
def nextcloud_preview(
    request: HttpRequest, response: HttpResponse, payload: NextcloudAttemptIn
) -> NextcloudPreviewOut:
    return NextcloudPreviewOut(
        **_run(confirmation.preview, request, response, payload)
    )


@integrations_router.post(
    "/nextcloud/confirm",
    operation_id="nextcloud_link_confirm",
    response={200: OkOut, **ATTEMPT_ERRORS},
)
def nextcloud_confirm(
    request: HttpRequest, response: HttpResponse, payload: NextcloudAttemptIn
) -> OkOut:
    name = _run(confirmation.confirm, request, response, payload)
    response.delete_cookie(name, path="/", samesite="Lax")
    return OkOut(ok=True)


@integrations_router.post(
    "/nextcloud/cancel",
    operation_id="nextcloud_link_cancel",
    response={200: OkOut, **ATTEMPT_ERRORS},
)
def nextcloud_cancel(
    request: HttpRequest, response: HttpResponse, payload: NextcloudAttemptIn
) -> OkOut:
    name = _run(confirmation.cancel, request, response, payload)
    response.delete_cookie(name, path="/", samesite="Lax")
    return OkOut(ok=True)


class MappedFeatureGroupOut(Schema):
    slug: str
    name: str


class NextcloudAccountOut(Schema):
    linked: bool
    status: Literal[
        "fresh", "stale", "unavailable", "authorization_required", "unlinked"
    ]
    account_id: int | None = None
    sub: str | None = None
    username: str | None = None
    name: str | None = None
    avatar_url: str | None = None
    groups: list[str] | None = None
    feature_groups: list[MappedFeatureGroupOut] | None = None
    synced_at: datetime | None = None
    groups_expires_at: datetime | None = None
    sync_delayed: bool = False


class NextcloudUnlinkIn(Schema):
    model_config = ConfigDict(extra="forbid")
    account_id: PositiveInt


class NextcloudUnlinkOut(Schema):
    linked: bool = False
    revocation: Literal["queued", "no_credentials", "unlinked"]


@integrations_router.get(
    "/nextcloud",
    operation_id="nextcloud_account",
    response={200: NextcloudAccountOut, 401: ErrorOut},
)
def nextcloud_account(
    request: HttpRequest, response: HttpResponse
) -> NextcloudAccountOut:
    response["Cache-Control"] = "no-store"
    return NextcloudAccountOut(**accounts.account_info(request))


@integrations_router.post(
    "/nextcloud/unlink",
    operation_id="nextcloud_unlink",
    response={
        200: NextcloudUnlinkOut,
        401: ErrorOut,
        409: ErrorOut,
        422: ErrorOut,
    },
)
def nextcloud_unlink(
    request: HttpRequest, response: HttpResponse, payload: NextcloudUnlinkIn
) -> NextcloudUnlinkOut:
    response["Cache-Control"] = "no-store"
    return NextcloudUnlinkOut(
        revocation=accounts.unlink(request, payload.account_id)
    )
