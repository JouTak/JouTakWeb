from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from accounts.api.errors import raise_structured_error
from accounts.services.email_delivery import (
    describe_delivery,
    latest_confirmation_tracker,
    pending_email_address,
)
from accounts.services.personalization import personalization_complete
from allauth.account.models import EmailAddress
from core.models import UserProfile
from django.contrib.auth import get_user_model
from featureflags.registry import PERSONALIZATION_FLAG_KEYS
from featureflags.services import RequestEvaluationContext, evaluate_many

User = get_user_model()
PROFILE_PERSONALIZATION_REQUIRED = "PROFILE_PERSONALIZATION_REQUIRED"
PROFILE_FIELDS_INCOMPLETE = "PROFILE_FIELDS_INCOMPLETE"
EMAIL_VERIFICATION_REQUIRED = "EMAIL_VERIFICATION_REQUIRED"
PERSONALIZATION_CONTEXT_COMPLETE = "complete"
PERSONALIZATION_CONTEXT_NEW_REGISTRATION = "new_registration"
PERSONALIZATION_CONTEXT_LEGACY_REQUIRED = "legacy_required"
PERSONALIZATION_PROMPT_NONE = "none"
PERSONALIZATION_PROMPT_REGISTRATION_SETUP = "registration_setup"
PERSONALIZATION_PROMPT_MIGRATION_NOTICE = "migration_notice"


def _feature_enabled(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


@dataclass(slots=True)
class AccountStatusService:
    @staticmethod
    def is_email_verified(user: User) -> bool:
        primary = EmailAddress.objects.filter(user=user, primary=True).first()
        return bool(primary and primary.verified)

    @staticmethod
    def profile_complete(profile: UserProfile) -> tuple[bool, list[str]]:
        return personalization_complete(profile)

    @staticmethod
    def personalization_features(
        user: User,
        decisions: Mapping[str, bool | str] | None = None,
    ) -> dict[str, bool | str]:
        """Resolve personalization flags with the normal DB-aware engine.

        BFF callers pass the decisions they already evaluated for the request,
        which keeps the viewer and the top-level ``features`` object on the
        exact same snapshot. Other account flows evaluate the missing values
        with the authenticated user as targeting context.
        """
        resolved = {
            key: value
            for key, value in (decisions or {}).items()
            if key in PERSONALIZATION_FLAG_KEYS
        }
        missing = [
            key for key in PERSONALIZATION_FLAG_KEYS if key not in resolved
        ]
        if missing:
            resolved.update(
                evaluate_many(
                    RequestEvaluationContext(user=user, page="account"),
                    missing,
                )
            )
        return resolved

    @staticmethod
    def get_status(
        user: User,
        profile: UserProfile | None = None,
        *,
        feature_decisions: Mapping[str, bool | str] | None = None,
    ) -> dict[str, Any]:
        p = profile or UserProfile.objects.get_or_create(user=user)[0]
        personalization_features = (
            AccountStatusService.personalization_features(
                user,
                feature_decisions,
            )
        )
        email_verified = AccountStatusService.is_email_verified(user)
        complete, missing = AccountStatusService.profile_complete(p)
        profile_state = "personalized" if complete else "basic"
        if complete:
            personalization_context = PERSONALIZATION_CONTEXT_COMPLETE
            personalization_prompt_variant = PERSONALIZATION_PROMPT_NONE
        elif (
            getattr(p, "personalization_origin", "")
            == UserProfile.PERSONALIZATION_ORIGIN_LEGACY
        ):
            personalization_context = PERSONALIZATION_CONTEXT_LEGACY_REQUIRED
            personalization_prompt_variant = (
                PERSONALIZATION_PROMPT_MIGRATION_NOTICE
            )
        else:
            personalization_context = PERSONALIZATION_CONTEXT_NEW_REGISTRATION
            personalization_prompt_variant = (
                PERSONALIZATION_PROMPT_REGISTRATION_SETUP
            )
        blocking_reasons: list[str] = []
        if not complete:
            blocking_reasons.append(PROFILE_FIELDS_INCOMPLETE)

        # The state of the mail to the address awaiting confirmation: an
        # unverified primary one, or the new one of a pending change (the
        # old primary address may stay verified meanwhile).
        delivery_data = None
        pending = pending_email_address(user)
        if pending is not None:
            last_task = latest_confirmation_tracker(user, pending.email)
            if last_task:
                delivery_data = describe_delivery(last_task)

        return {
            "email_verified": email_verified,
            "email_delivery": delivery_data,
            "profile_complete": complete,
            # Backward-compat fields: now tied to profile personalization only.
            "account_active": complete,
            "registration_completed": complete,
            "profile_state": profile_state,
            "profile_tier": (
                "advanced" if profile_state == "personalized" else "basic"
            ),
            "blocking_reasons": blocking_reasons,
            "personalization_ui_enabled": _feature_enabled(
                personalization_features["profile_personalization_ui"]
            ),
            "personalization_interstitial_enabled": _feature_enabled(
                personalization_features[
                    "profile_personalization_interstitial"
                ]
            ),
            "personalization_enforce_enabled": _feature_enabled(
                personalization_features["profile_personalization_enforce"]
            ),
            "personalization_context": personalization_context,
            "personalization_prompt_variant": personalization_prompt_variant,
            "missing_fields": missing,
        }

    @staticmethod
    def require_email_verified(user: User) -> None:
        """Gate for actions that need a confirmed e-mail address.

        Call it in the service or endpoint of every such action. It looks
        only at the address, never at the delivery state of the mail, so
        a mail outage does not restrict users who already confirmed it,
        and confirming the address lifts the restriction at once. Other
        checks (personalization, MFA, permissions) stay independent.
        """
        if AccountStatusService.is_email_verified(user):
            return
        raise_structured_error(
            403,
            detail="Email verification is required for this action",
            error_code=EMAIL_VERIFICATION_REQUIRED,
            blocking_reasons=[EMAIL_VERIFICATION_REQUIRED],
        )

    @staticmethod
    def require_personalized_profile(user: User) -> None:
        status = AccountStatusService.get_status(user)
        if not status.get("personalization_enforce_enabled"):
            return
        if status["profile_state"] == "personalized":
            return
        raise_structured_error(
            403,
            detail=("Profile personalization is required for this action"),
            error_code=PROFILE_PERSONALIZATION_REQUIRED,
            blocking_reasons=status.get("blocking_reasons", []),
        )

    @staticmethod
    def require_active(user: User) -> None:
        # Backward-compat alias: profile personalization is no longer required
        # for security and OAuth flows.
        return
