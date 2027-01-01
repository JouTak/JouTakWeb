"""Short database transitions. Never perform provider I/O under a row lock."""

import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from allauth.headless import app_settings
from allauth.socialaccount.models import SocialAccount
from core.models import (
    UserSessionMeta,
    session_token_digest,
    session_token_digest_matches,
)
from django.contrib.auth import HASH_SESSION_KEY, SESSION_KEY, get_user_model
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from integrations.models import ExternalLinkAttempt, link_digest
from integrations.services.revocation import enqueue_revocation

Status = ExternalLinkAttempt.Status
Operation = ExternalLinkAttempt.Operation


class InvalidLinkAttemptError(Exception):
    """Expose the same failure for unknown, stale and mismatched attempts."""


def check_session(user_id, token: str) -> None:
    if not token or token != token.strip():
        raise InvalidLinkAttemptError
    session = app_settings.TOKEN_STRATEGY.lookup_session(token)
    if session is None or session.get(SESSION_KEY) != str(user_id):
        raise InvalidLinkAttemptError
    user = get_user_model().objects.filter(pk=user_id, is_active=True).first()
    if not user or not constant_time_compare(
        session.get(HASH_SESSION_KEY, ""), user.get_session_auth_hash()
    ):
        raise InvalidLinkAttemptError


@transaction.atomic
def start_attempt(
    *,
    user,
    provider: str,
    operation: Operation,
    session_token: str,
    state: str,
) -> tuple[ExternalLinkAttempt, str]:
    """Return a fresh secret for an HttpOnly cookie scoped to this attempt."""
    check_session(user.pk, session_token)
    digest = session_token_digest(session_token)
    # The current Allauth SessionTokenStrategy uses the session key as token.
    meta, _ = UserSessionMeta.objects.select_for_update().get_or_create(
        user=user,
        session_key=session_token,
        defaults={"session_token_digest": digest},
    )
    if meta.revoked_at or meta.session_token_digest not in (None, "", digest):
        raise InvalidLinkAttemptError
    if not meta.session_token_digest:
        meta.session_token_digest = digest
        meta.save(update_fields=["session_token_digest"])
    browser_token = secrets.token_urlsafe(32)
    attempt = ExternalLinkAttempt.start(
        user=user,
        provider=provider,
        operation=operation,
        session_token=session_token,
        browser_token=browser_token,
        state=state,
    )
    return attempt, browser_token


def _locked(*, statuses: tuple[Status, ...], **lookup) -> ExternalLinkAttempt:
    try:
        attempt = ExternalLinkAttempt.objects.select_for_update().get(**lookup)
    except ExternalLinkAttempt.DoesNotExist:
        raise InvalidLinkAttemptError from None
    if attempt.status not in statuses or attempt.is_expired:
        raise InvalidLinkAttemptError
    return attempt


def _verify_binding(
    attempt: ExternalLinkAttempt,
    browser_token: str,
    session_token: str | None = None,
) -> None:
    if (
        not browser_token
        or not browser_token.strip()
        or not constant_time_compare(
            attempt.browser_digest, link_digest("browser", browser_token)
        )
    ):
        raise InvalidLinkAttemptError
    try:
        meta = UserSessionMeta.objects.select_for_update().get(
            user_id=attempt.user_id,
            session_token_digest=attempt.session_token_digest,
            revoked_at__isnull=True,
        )
    except (
        UserSessionMeta.DoesNotExist,
        UserSessionMeta.MultipleObjectsReturned,
    ):
        raise InvalidLinkAttemptError from None
    if not session_token_digest_matches(
        attempt.session_token_digest, meta.session_key
    ):
        raise InvalidLinkAttemptError
    if session_token is not None and not constant_time_compare(
        session_token, meta.session_key
    ):
        raise InvalidLinkAttemptError
    check_session(attempt.user_id, meta.session_key)


def _transition(
    attempt: ExternalLinkAttempt,
    target: Status,
    *,
    result: bytes | None = None,
) -> None:
    # Recheck after any lock waits, including on backends without FOR UPDATE.
    updated = ExternalLinkAttempt.objects.filter(
        pk=attempt.pk, status=attempt.status, expires_at__gt=timezone.now()
    ).update(
        status=target, encrypted_oidc_context=None, encrypted_result=result
    )
    if updated != 1:
        raise InvalidLinkAttemptError
    attempt.status = target
    attempt.encrypted_result = result
    # Only the successful claimant needs the encrypted verifier in memory.
    if target != Status.PROCESSING:
        attempt.encrypted_oidc_context = None


@transaction.atomic(durable=True)
def claim_callback(
    *, provider: str, state: str, browser_token: str
) -> ExternalLinkAttempt:
    """Call from a non_atomic_requests view before exchanging the code."""
    if not state or not state.strip():
        raise InvalidLinkAttemptError
    attempt = _locked(
        statuses=(Status.PENDING,),
        provider=provider,
        state_digest=link_digest("state", state),
    )
    _verify_binding(attempt, browser_token)
    _transition(attempt, Status.PROCESSING)
    return attempt


@transaction.atomic
def await_confirmation(
    *,
    attempt_id: UUID,
    browser_token: str,
    encrypted_result: bytes | None = None,
) -> None:
    """Call alongside persistence of the verified temporary result."""
    attempt = _locked(pk=attempt_id, statuses=(Status.PROCESSING,))
    if attempt.operation not in (Operation.CONNECT, Operation.REPLACE):
        raise InvalidLinkAttemptError
    _verify_binding(attempt, browser_token)
    _transition(attempt, Status.AWAITING_CONFIRMATION, result=encrypted_result)


@transaction.atomic
def fail_attempt(*, attempt_id: UUID, denied: bool = False) -> None:
    """Internal only, after a claimed callback fails verification."""
    attempt = _locked(pk=attempt_id, statuses=(Status.PROCESSING,))
    _transition(attempt, Status.CANCELLED if denied else Status.FAILED)


@transaction.atomic
def cancel_attempt(
    *, attempt_id: UUID, user, session_token: str, browser_token: str
) -> None:
    attempt = _locked(
        pk=attempt_id,
        user=user,
        statuses=(
            Status.PENDING,
            Status.PROCESSING,
            Status.AWAITING_CONFIRMATION,
        ),
    )
    if not session_token:
        raise InvalidLinkAttemptError
    _verify_binding(attempt, browser_token, session_token)
    enqueue_revocation(attempt.encrypted_result)
    _transition(attempt, Status.CANCELLED)


@contextmanager
def pending_attempt(
    *, attempt_id: UUID, user, session_token: str, browser_token: str
) -> Iterator[ExternalLinkAttempt]:
    """Lock and authenticate the pending result for preview or confirmation."""
    with transaction.atomic():
        attempt = _locked(
            pk=attempt_id, user=user, statuses=(Status.AWAITING_CONFIRMATION,)
        )
        if not session_token or attempt.operation not in (
            Operation.CONNECT,
            Operation.REPLACE,
        ):
            raise InvalidLinkAttemptError
        _verify_binding(attempt, browser_token, session_token)
        yield attempt


@contextmanager
def confirm_attempt(
    *, attempt_id: UUID, user, session_token: str, browser_token: str
) -> Iterator[ExternalLinkAttempt]:
    """Persist the link here so a failed write rolls back both changes."""
    with pending_attempt(
        attempt_id=attempt_id,
        user=user,
        session_token=session_token,
        browser_token=browser_token,
    ) as attempt:
        yield attempt
        _transition(attempt, Status.COMPLETED)


@contextmanager
def reconnect_attempt(
    *, attempt_id: UUID, browser_token: str, verified_sub: str
) -> Iterator[SocialAccount]:
    """Only renew credentials for the already linked, verified identity."""
    with transaction.atomic():
        attempt = _locked(pk=attempt_id, statuses=(Status.PROCESSING,))
        if attempt.operation != Operation.RECONNECT or not verified_sub:
            raise InvalidLinkAttemptError
        _verify_binding(attempt, browser_token)
        try:
            account = SocialAccount.objects.select_for_update().get(
                user_id=attempt.user_id,
                provider=attempt.provider,
                uid=verified_sub,
            )
        except SocialAccount.DoesNotExist:
            raise InvalidLinkAttemptError from None
        yield account
        _transition(attempt, Status.COMPLETED)
