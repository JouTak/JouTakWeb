from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from uuid import uuid4

from allauth.headless.contrib.ninja.security import x_session_token_auth
from django.conf import settings
from django.core import signing
from django.db.models import Q
from django.http import HttpRequest, HttpResponse
from integrations.services.groups import mapped_group_ids, mapped_user_ids
from openfeature.evaluation_context import (
    EvaluationContext as OpenFeatureEvaluationContext,
)
from openfeature.flag_evaluation import FlagResolutionDetails, Reason

from featureflags.models import (
    AssignmentSubjectType,
    ExperimentAssignment,
    FeatureDefinition,
    FeatureGroup,
    FeatureKind,
    FeatureOverrideScope,
    FeatureRule,
    FeatureRuleType,
)
from featureflags.registry import (
    canonical_variant_token,
    get_default_value,
    get_required_group_slug,
    get_rollout_policy,
    is_audience_allowed,
    is_staff_preview_allowed,
    is_valid_override_value,
)

logger = logging.getLogger(__name__)

FEATURE_OVERRIDE_QUERY_PREFIX = "ff_"
FEATURE_OVERRIDE_CLEAR_QUERY = "ff_clear_overrides"
FEATURE_OVERRIDE_SIGNING_SALT = "featureflags.override_cookie.v2"
ANONYMOUS_ID_SIGNING_SALT = "featureflags.anonymous_id.v1"
FEATURE_OVERRIDE_COOKIE_VERSION = 1
FEATURE_OVERRIDE_COOKIE_MAX_BYTES = 4096
_UUID_HEX_RE = re.compile(r"^[0-9a-f]{32}$")


def _get_default_features() -> dict[str, dict]:
    """Lazy accessor for default feature specs from registry."""
    from featureflags.registry import FEATURE_REGISTRY

    result = {}
    for key, spec in FEATURE_REGISTRY.items():
        result[key] = {
            "kind": (
                FeatureKind.VARIANT
                if spec["kind"] == "variant"
                else FeatureKind.BOOLEAN
            ),
            "default": get_default_value(key),
            "sticky_assignment": spec.get("sticky", False),
        }
    return result


@dataclass(slots=True, frozen=True)
class OpenFeatureUser:
    """Lightweight stand-in for ``request.user`` used when we rebuild
    a :class:`RequestEvaluationContext` from an OpenFeature evaluation
    context (e.g. inside the OpenFeature provider).

    Intentionally duck-types the fields our rules look at — nothing
    more, nothing less — so we don't accidentally grow a parallel User
    model.
    """

    pk: int
    is_staff: bool = False
    is_authenticated: bool = True


@dataclass(slots=True)
class RequestEvaluationContext:
    request: HttpRequest | None = None
    user: object | None = None
    anonymous_id: str | None = None
    page: str = ""
    request_overrides: dict[str, str] | None = None
    _required_group_ids: dict[str, int | None] = field(
        default_factory=dict,
        init=False,
        repr=False,
    )

    @property
    def user_id(self) -> int | None:
        user = self.user
        if user is None or not getattr(user, "is_authenticated", False):
            return None
        return int(user.pk)

    @property
    def is_staff(self) -> bool:
        user = self.user
        return bool(
            user
            and getattr(user, "is_authenticated", False)
            and getattr(user, "is_staff", False)
        )

    @property
    def has_identity(self) -> bool:
        """True when we can bucket this request deterministically.

        An empty ``identity_key`` (no user, no anonymous cookie) would
        otherwise collapse every anonymous visitor into the same bucket
        and either include or exclude all of them from a percentage
        rollout together, which defeats the point.
        """

        return self.user_id is not None or bool(self.anonymous_id)

    @property
    def identity_key(self) -> str:
        if self.user_id is not None:
            return f"user:{self.user_id}"
        if self.anonymous_id:
            return f"anon:{self.anonymous_id}"
        return ""


@dataclass(slots=True)
class FeatureSpec:
    key: str
    kind: str
    default_value: bool | str
    sticky_assignment: bool = False


def resolve_optional_user(request: HttpRequest) -> object | None:
    user = x_session_token_auth(request)
    if user is not None:
        request.user = user
        return user
    user = getattr(request, "user", None)
    if user and getattr(user, "is_authenticated", False):
        return user
    return None


def extract_or_create_anonymous_id(request: HttpRequest) -> tuple[str, bool]:
    """Extract a signed anonymous ID or create a new one."""
    cookie_name = settings.FEATURE_FLAG_ANONYMOUS_ID_COOKIE
    raw = (request.COOKIES.get(cookie_name) or "").strip()
    if not raw:
        return uuid4().hex, True

    max_age = settings.FEATURE_FLAG_ANONYMOUS_ID_COOKIE_MAX_AGE
    try:
        value = signing.loads(
            raw,
            salt=ANONYMOUS_ID_SIGNING_SALT,
            max_age=max_age,
        )
        if isinstance(value, str) and _UUID_HEX_RE.match(value):
            return value, False
    except signing.BadSignature:
        logger.debug(
            "featureflags.anonymous_id.invalid_signed_cookie",
            extra={"raw_length": len(raw)},
        )

    logger.warning(
        "featureflags.anonymous_id.invalid_cookie",
        extra={"raw_length": len(raw)},
    )
    return uuid4().hex, True


def _can_use_request_overrides(user: object | None) -> bool:
    return bool(
        user
        and getattr(user, "is_authenticated", False)
        and getattr(user, "is_staff", False)
    )


def read_override_cookie(
    request: HttpRequest,
    *,
    user: object | None,
) -> dict[str, str]:
    raw = request.COOKIES.get(settings.FEATURE_FLAG_OVERRIDE_COOKIE)
    if not raw or len(raw.encode("utf-8")) > FEATURE_OVERRIDE_COOKIE_MAX_BYTES:
        return {}
    if not _can_use_request_overrides(user):
        return {}
    max_age = getattr(
        settings,
        "FEATURE_FLAG_OVERRIDE_COOKIE_MAX_AGE",
        getattr(
            settings,
            "FEATURE_FLAG_ANONYMOUS_ID_COOKIE_MAX_AGE",
            60 * 60 * 24 * 30,
        ),
    )
    try:
        payload = signing.loads(
            raw,
            salt=FEATURE_OVERRIDE_SIGNING_SALT,
            max_age=max_age,
        )
    except signing.BadSignature:
        return {}
    if (
        not isinstance(payload, dict)
        or payload.get("version") != FEATURE_OVERRIDE_COOKIE_VERSION
        or payload.get("staff_user_id") != getattr(user, "pk", None)
        or not isinstance(payload.get("overrides"), dict)
    ):
        return {}
    return {
        str(key): str(value)
        for key, value in payload["overrides"].items()
        if is_staff_preview_allowed(str(key))
        and is_valid_override_value(str(key), value)
    }


def set_override_cookie(
    response: HttpResponse,
    *,
    user: object,
    overrides: dict[str, object],
) -> dict[str, str]:
    """Persist an allowlisted, staff-bound preview payload."""
    if not _can_use_request_overrides(user):
        raise PermissionError("Feature previews require an active staff user")
    validated = {
        str(key): str(value)
        for key, value in overrides.items()
        if is_staff_preview_allowed(str(key))
        and is_valid_override_value(str(key), value)
    }
    if len(validated) != len(overrides):
        raise ValueError("Unknown feature flag or invalid preview value")
    payload = {
        "version": FEATURE_OVERRIDE_COOKIE_VERSION,
        "staff_user_id": user.pk,
        "overrides": validated,
    }
    encoded = signing.dumps(payload, salt=FEATURE_OVERRIDE_SIGNING_SALT)
    if len(encoded.encode("utf-8")) > FEATURE_OVERRIDE_COOKIE_MAX_BYTES:
        raise ValueError("Feature preview payload is too large")
    logger.info(
        "featureflags.override.updated",
        extra={
            "user_id": user.pk,
            "resulting_overrides": validated,
        },
    )
    max_age = getattr(
        settings,
        "FEATURE_FLAG_OVERRIDE_COOKIE_MAX_AGE",
        settings.FEATURE_FLAG_ANONYMOUS_ID_COOKIE_MAX_AGE,
    )
    response.set_cookie(
        settings.FEATURE_FLAG_OVERRIDE_COOKIE,
        encoded,
        max_age=max_age,
        httponly=True,
        samesite="Lax",
        secure=not settings.DEBUG,
    )
    return validated


def clear_override_cookie(response: HttpResponse) -> None:
    response.delete_cookie(settings.FEATURE_FLAG_OVERRIDE_COOKIE)


def ensure_anonymous_cookie(
    response: HttpResponse, anonymous_id: str, *, created: bool
) -> None:
    """Set the anonymous ID cookie in signed form.

    Only writes if `created=True` (new ID or legacy migration).
    """
    if not created:
        return
    signed_value = signing.dumps(anonymous_id, salt=ANONYMOUS_ID_SIGNING_SALT)
    response.set_cookie(
        settings.FEATURE_FLAG_ANONYMOUS_ID_COOKIE,
        signed_value,
        max_age=settings.FEATURE_FLAG_ANONYMOUS_ID_COOKIE_MAX_AGE,
        httponly=True,
        samesite="Lax",
        secure=not settings.DEBUG,
    )


def build_context(
    request: HttpRequest,
    *,
    page: str = "",
    response: HttpResponse | None = None,
) -> tuple[RequestEvaluationContext, bool]:
    user = resolve_optional_user(request)
    anonymous_id, created = extract_or_create_anonymous_id(request)
    overrides = read_override_cookie(request, user=user)
    if response is not None:
        ensure_anonymous_cookie(response, anonymous_id, created=created)
        if (
            request.COOKIES.get(settings.FEATURE_FLAG_OVERRIDE_COOKIE)
            and not overrides
        ):
            clear_override_cookie(response)
    return (
        RequestEvaluationContext(
            request=request,
            user=user,
            anonymous_id=anonymous_id,
            page=page,
            request_overrides=overrides,
        ),
        created,
    )


def _coerce_value(kind: str, value: object) -> bool | str:
    if kind == FeatureKind.BOOLEAN:
        if isinstance(value, bool):
            return value
        normalized = str(value).strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
        raise ValueError(f"Invalid boolean feature value: {value!r}")
    return str(value)


def _validated_feature_value(
    feature: FeatureDefinition,
    value: object,
) -> bool | str | None:
    if not is_valid_override_value(feature.key, value):
        logger.warning(
            "featureflags.invalid_stored_value",
            extra={"flag": feature.key, "value": str(value)[:64]},
        )
        return None
    try:
        return _coerce_value(feature.kind, value)
    except ValueError:
        return None


def _safe_default(feature: FeatureDefinition) -> bool | str:
    # Guarded definitions are code-first and deliberately fail closed. A
    # stale/manual database edit must not replace their policy safe default.
    try:
        policy = get_rollout_policy(feature.key)
    except KeyError:
        policy = None
    if policy and policy.safe_default is not None:
        return policy.safe_default
    value = _validated_feature_value(feature, feature.default_value)
    if value is not None:
        return value
    try:
        return get_default_value(feature.key)
    except KeyError:
        return False


def get_effective_default(feature: FeatureDefinition) -> bool | str:
    """Return the fallback the runtime uses for this definition's state."""
    if not feature.active:
        try:
            return _coerce_value(feature.kind, get_default_value(feature.key))
        except KeyError, ValueError:
            return False
    return _safe_default(feature)


def _reason_for_match(source: str) -> Reason:
    if source == "rule":
        return Reason.TARGETING_MATCH
    if source == "override":
        return Reason.STATIC
    return Reason.DEFAULT


def _bucket_percent(
    identity_key: str, feature_key: str, page: str = ""
) -> int:
    payload = f"{feature_key}:{page}:{identity_key}".encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    return int(digest[:8], 16) % 100


def effective_member_count(group: FeatureGroup) -> int:
    manual = group.members.order_by().values_list("pk", flat=True)
    return manual.union(mapped_user_ids(group.pk)).count()


def effective_groups(user_id):
    """Combine manual and current external grants without copying rows."""
    manual = FeatureGroup.objects.filter(members__pk=user_id).values("pk")
    return FeatureGroup.objects.filter(
        Q(pk__in=manual) | Q(pk__in=mapped_group_ids(user_id))
    )


def _rule_matches(
    rule: FeatureRule, context: RequestEvaluationContext
) -> bool:
    if not rule.enabled:
        return False
    if rule.page and rule.page != context.page:
        return False
    user_id = context.user_id
    anonymous_id = context.anonymous_id or ""

    if rule.rule_type == FeatureRuleType.EVERYONE:
        return True
    if rule.rule_type == FeatureRuleType.AUTHENTICATED:
        return user_id is not None
    if rule.rule_type == FeatureRuleType.STAFF:
        return context.is_staff
    if rule.rule_type == FeatureRuleType.GROUP:
        if user_id is None:
            return False
        try:
            group_ids = [int(gid) for gid in rule.group_ids if gid]
        except TypeError, ValueError:
            logger.warning(
                "featureflags.invalid_group_ids",
                extra={"flag": rule.feature.key, "rule_id": rule.pk},
            )
            return False
        if not group_ids:
            return False
        return effective_groups(user_id).filter(pk__in=group_ids).exists()
    if rule.rule_type == FeatureRuleType.USER_ALLOWLIST:
        return user_id is not None and str(user_id) in {
            str(v) for v in rule.actor_ids
        }
    if rule.rule_type == FeatureRuleType.USER_DENYLIST:
        return user_id is not None and str(user_id) in {
            str(v) for v in rule.actor_ids
        }
    if rule.rule_type == FeatureRuleType.ANONYMOUS_ALLOWLIST:
        return anonymous_id and anonymous_id in {
            str(v) for v in rule.actor_ids
        }
    if rule.rule_type == FeatureRuleType.ANONYMOUS_DENYLIST:
        return anonymous_id and anonymous_id in {
            str(v) for v in rule.actor_ids
        }
    if rule.rule_type == FeatureRuleType.PERCENTAGE:
        # Without a stable identity we'd bucket every anonymous visitor
        # identically, i.e. either flip the rule on for all of them at
        # once or leave everyone out — both of which break the point of
        # a percentage rollout. Treat as non-match instead.
        if not context.has_identity:
            return False
        percentage = max(0, min(int(rule.percentage or 0), 100))
        return (
            _bucket_percent(
                context.identity_key, rule.feature.key, context.page
            )
            < percentage
        )
    logger.warning(
        "featureflags: unknown rule_type %r on feature %s (rule id=%s)",
        rule.rule_type,
        rule.feature.key,
        rule.pk,
    )
    return False


def _rule_result(rule: FeatureRule) -> bool | str:
    if rule.rule_type in {
        FeatureRuleType.USER_DENYLIST,
        FeatureRuleType.ANONYMOUS_DENYLIST,
    }:
        return _safe_default(rule.feature)
    return rule.value


def _required_group_id_for_context(
    feature_key: str,
    context: RequestEvaluationContext,
) -> int | None:
    """Resolve and cache the required rollout group for this actor."""
    slug = get_required_group_slug(feature_key)
    if not slug or context.user_id is None:
        return None
    if slug not in context._required_group_ids:
        context._required_group_ids[slug] = (
            effective_groups(context.user_id)
            .filter(slug=slug)
            .values_list("pk", flat=True)
            .first()
        )
    return context._required_group_ids[slug]


def _policy_value_allowed(
    feature: FeatureDefinition,
    value: object,
    context: RequestEvaluationContext,
    *,
    source: str,
    rule: FeatureRule | None = None,
) -> bool:
    """Apply registry policy to previews and guarded rollout values.

    A guarded value is only valid through an allowed persistent audience (and
    its required group, when configured). The only other supported source is
    an explicit staff preview when the policy allows one.
    """
    try:
        policy = get_rollout_policy(feature.key)
    except KeyError:
        return False
    if source == "request_override":
        return context.is_staff and policy.allow_staff_preview
    guarded_value = policy.guarded_value
    if guarded_value is None or canonical_variant_token(
        value
    ) != canonical_variant_token(guarded_value):
        return True
    if source == "sticky":
        return policy.allow_sticky
    if source != "rule" or rule is None:
        return False
    if not is_audience_allowed(feature.key, rule.rule_type):
        return False
    if rule.rule_type == FeatureRuleType.EVERYONE:
        return policy.allow_public
    required_group_slug = policy.required_group_slug
    if not required_group_slug:
        return True
    if rule.rule_type != FeatureRuleType.GROUP:
        return False
    required_group_id = _required_group_id_for_context(feature.key, context)
    if required_group_id is None:
        return False
    return str(required_group_id) in {str(value) for value in rule.group_ids}


def _db_override(
    feature: FeatureDefinition,
    context: RequestEvaluationContext,
) -> str | None:
    matches: dict[str, str] = {}
    for override in feature.overrides.all():
        if not override.enabled:
            continue
        if override.scope_type == FeatureOverrideScope.GLOBAL:
            matches[FeatureOverrideScope.GLOBAL] = override.value
        elif (
            override.scope_type == FeatureOverrideScope.USER
            and context.user_id is not None
            and override.scope_value == str(context.user_id)
        ):
            matches[FeatureOverrideScope.USER] = override.value
        elif (
            override.scope_type == FeatureOverrideScope.ANONYMOUS
            and context.user_id is None
            and context.anonymous_id
            and override.scope_value == context.anonymous_id
        ):
            matches[FeatureOverrideScope.ANONYMOUS] = override.value
    for scope in (
        FeatureOverrideScope.USER,
        FeatureOverrideScope.ANONYMOUS,
        FeatureOverrideScope.GLOBAL,
    ):
        if scope in matches:
            return matches[scope]
    return None


def _definition_for_key(key: str) -> FeatureDefinition | None:
    return (
        FeatureDefinition.objects.prefetch_related("rules", "overrides")
        .filter(key=key, active=True)
        .first()
    )


def get_feature_spec(key: str) -> FeatureSpec | None:
    feature = _definition_for_key(key)
    if feature is not None:
        try:
            allow_sticky = get_rollout_policy(feature.key).allow_sticky
        except KeyError:
            allow_sticky = True
        return FeatureSpec(
            key=feature.key,
            kind=feature.kind,
            default_value=_safe_default(feature),
            sticky_assignment=feature.sticky_assignment and allow_sticky,
        )

    default_spec = _get_default_features().get(key)
    if default_spec is None:
        return None

    return FeatureSpec(
        key=key,
        kind=default_spec["kind"],
        default_value=_coerce_value(
            default_spec["kind"],
            default_spec["default"],
        ),
        sticky_assignment=bool(default_spec.get("sticky_assignment", False)),
    )


def _assignment_subject(
    context: RequestEvaluationContext,
) -> tuple[str, str] | None:
    if context.user_id is not None:
        return AssignmentSubjectType.USER, str(context.user_id)
    if context.anonymous_id:
        return AssignmentSubjectType.ANONYMOUS, context.anonymous_id
    return None


def _sticky_assignment(
    feature: FeatureDefinition,
    context: RequestEvaluationContext,
) -> str | None:
    subject = _assignment_subject(context)
    try:
        allow_sticky = get_rollout_policy(feature.key).allow_sticky
    except KeyError:
        allow_sticky = True
    if not feature.sticky_assignment or not allow_sticky or subject is None:
        return None
    subject_type, subject_key = subject
    assignment = feature.assignments.filter(
        subject_type=subject_type,
        subject_key=subject_key,
        page=context.page,
    ).first()
    return assignment.value if assignment else None


def _persist_assignment(
    feature: FeatureDefinition, context: RequestEvaluationContext, value: str
) -> None:
    subject = _assignment_subject(context)
    try:
        allow_sticky = get_rollout_policy(feature.key).allow_sticky
    except KeyError:
        allow_sticky = True
    if not feature.sticky_assignment or not allow_sticky or subject is None:
        return
    subject_type, subject_key = subject
    ExperimentAssignment.objects.update_or_create(
        feature=feature,
        subject_type=subject_type,
        subject_key=subject_key,
        page=context.page,
        defaults={"value": value},
    )


def _evaluate_definition(
    feature: FeatureDefinition,
    context: RequestEvaluationContext,
) -> tuple[bool | str, Reason, str | None]:
    overrides = context.request_overrides or {}
    if feature.key in overrides:
        value = _validated_feature_value(feature, overrides[feature.key])
        if value is not None and _policy_value_allowed(
            feature,
            value,
            context,
            source="request_override",
        ):
            return value, _reason_for_match("override"), str(value)

    db_override = _db_override(feature, context)
    if db_override is not None:
        value = _validated_feature_value(feature, db_override)
        if value is not None and _policy_value_allowed(
            feature,
            value,
            context,
            source="db_override",
        ):
            return value, _reason_for_match("override"), str(value)

    sticky_value = _sticky_assignment(feature, context)
    if sticky_value is not None:
        value = _validated_feature_value(feature, sticky_value)
        if value is not None and _policy_value_allowed(
            feature,
            value,
            context,
            source="sticky",
        ):
            return value, Reason.CACHED, str(value)

    for rule in feature.rules.all():
        if _rule_matches(rule, context):
            value = _rule_result(rule)
            coerced = _validated_feature_value(feature, value)
            if coerced is None:
                continue
            if not _policy_value_allowed(
                feature,
                coerced,
                context,
                source="rule",
                rule=rule,
            ):
                continue
            # A group grant can expire even when the experiment is sticky.
            if rule.rule_type != FeatureRuleType.GROUP:
                _persist_assignment(feature, context, str(coerced))
            return coerced, _reason_for_match("rule"), str(coerced)

    default_value = _safe_default(feature)
    return default_value, Reason.DEFAULT, str(default_value)


def to_openfeature_context(
    context: RequestEvaluationContext,
) -> OpenFeatureEvaluationContext:
    identity_key = context.identity_key
    attributes = {
        "user_id": context.user_id,
        "anonymous_id": context.anonymous_id,
        "page": context.page,
        "is_staff": context.is_staff,
        "identity_key": identity_key or None,
        "overrides": context.request_overrides or {},
    }
    return OpenFeatureEvaluationContext(
        targeting_key=identity_key or None,
        attributes={
            key: value
            for key, value in attributes.items()
            if value is not None
        },
    )


def from_openfeature_context(
    evaluation_context: OpenFeatureEvaluationContext | None,
) -> RequestEvaluationContext:
    attrs = dict(evaluation_context.attributes) if evaluation_context else {}
    targeting_key = (
        evaluation_context.targeting_key if evaluation_context else None
    )
    identity_key = str(targeting_key or attrs.get("identity_key") or "")
    user_id = attrs.get("user_id")
    anonymous_id = attrs.get("anonymous_id")
    if anonymous_id is None and identity_key.startswith("anon:"):
        anonymous_id = identity_key.split(":", 1)[1]
    raw_overrides = attrs.get("overrides") or {}
    request_overrides = (
        {str(key): str(value) for key, value in dict(raw_overrides).items()}
        if isinstance(raw_overrides, dict)
        else {}
    )

    user: OpenFeatureUser | None = None
    if user_id is not None:
        try:
            user = OpenFeatureUser(
                pk=int(user_id),
                is_staff=bool(attrs.get("is_staff", False)),
            )
        except TypeError, ValueError:
            user = None

    return RequestEvaluationContext(
        user=user,
        anonymous_id=str(anonymous_id) if anonymous_id else None,
        page=str(attrs.get("page") or ""),
        request_overrides=request_overrides,
    )


def resolve_flag_details(
    flag_key: str,
    kind: str,
    default_value: bool | str,
    evaluation_context: OpenFeatureEvaluationContext | None = None,
    *,
    definition: FeatureDefinition | None = None,
) -> FlagResolutionDetails[bool | str]:
    feature = definition or _definition_for_key(flag_key)
    if feature is None:
        registry_spec = _get_default_features().get(flag_key)
        resolved_default = default_value
        if registry_spec and registry_spec["kind"] == kind:
            resolved_default = _coerce_value(
                registry_spec["kind"],
                registry_spec["default"],
            )
        return FlagResolutionDetails(
            value=resolved_default,
            reason=Reason.DEFAULT,
            variant=str(resolved_default),
        )

    request_context = from_openfeature_context(evaluation_context)
    value, reason, variant = _evaluate_definition(feature, request_context)
    return FlagResolutionDetails(
        value=value,
        reason=reason,
        variant=variant,
    )


def _batch_load_definitions(
    keys: list[str] | tuple[str, ...],
) -> dict[str, FeatureDefinition]:
    """Batch load feature definitions in a single query."""
    return {
        d.key: d
        for d in FeatureDefinition.objects.prefetch_related(
            "rules", "overrides"
        )
        .filter(key__in=keys, active=True)
        .all()
    }


def evaluate_many(
    context: RequestEvaluationContext,
    keys: list[str] | tuple[str, ...],
) -> dict[str, bool | str]:
    """
    Batch-load definitions, rules, and overrides for several feature flags.

    Uses direct evaluation (bypassing OpenFeature SDK round-trip) for
    performance. Targeted group rules can still require membership lookups.
    The OpenFeature client remains available to trusted internal consumers via
    the provider interface.
    """
    definitions = _batch_load_definitions(keys)
    defaults = _get_default_features()
    resolved: dict[str, bool | str] = {}

    for key in keys:
        feature = definitions.get(key)
        if feature is not None:
            value, _reason, _variant = _evaluate_definition(feature, context)
            resolved[key] = value
        elif key in defaults:
            default_spec = defaults[key]
            resolved[key] = _coerce_value(
                default_spec["kind"], default_spec["default"]
            )
        else:
            resolved[key] = False

    return resolved
