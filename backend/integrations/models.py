import uuid
from datetime import timedelta

from core.models import session_token_digest
from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.crypto import salted_hmac

LINK_ATTEMPT_TTL = timedelta(minutes=10)


def link_digest(purpose: str, value: str) -> str:
    if not value.strip():
        raise ValueError(f"Missing {purpose}")
    return salted_hmac(
        f"integrations.ExternalLinkAttempt.{purpose}.v1",
        value,
        algorithm="sha256",
    ).hexdigest()


class ExternalLinkAttempt(models.Model):
    """Temporary correlation data for an authenticated account link flow."""

    class Operation(models.TextChoices):
        CONNECT = "connect", "Привязка"
        REPLACE = "replace", "Замена"
        RECONNECT = "reconnect", "Восстановление доступа"

    class Status(models.TextChoices):
        PENDING = "pending", "Ожидает возврата от провайдера"
        PROCESSING = "processing", "Проверка ответа"
        AWAITING_CONFIRMATION = "awaiting_confirmation", "Ждёт подтверждения"
        COMPLETED = "completed", "Завершена"
        CANCELLED = "cancelled", "Отменена"
        FAILED = "failed", "Ошибка"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="external_link_attempts",
    )
    provider = models.CharField(max_length=200)
    operation = models.CharField(max_length=16, choices=Operation.choices)
    status = models.CharField(
        max_length=32, choices=Status.choices, default=Status.PENDING
    )
    session_token_digest = models.CharField(max_length=64, editable=False)
    browser_digest = models.CharField(max_length=64, editable=False)
    state_digest = models.CharField(max_length=64, unique=True, editable=False)
    encrypted_oidc_context = models.BinaryField(null=True, editable=False)
    encrypted_result = models.BinaryField(null=True, editable=False)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(expires_at__gt=models.F("created_at")),
                name="link_attempt_positive_lifetime",
            ),
            models.CheckConstraint(
                condition=~(
                    models.Q(session_token_digest="")  # nosec B106
                    | models.Q(browser_digest="")
                    | models.Q(state_digest="")
                    | models.Q(provider="")
                ),
                name="link_attempt_has_bindings",
            ),
        ]

    @classmethod
    def start(
        cls,
        *,
        user,
        provider: str,
        operation: Operation,
        session_token: str,
        browser_token: str,
        state: str,
    ) -> "ExternalLinkAttempt":
        token_digest = session_token_digest(session_token)
        if not token_digest or not provider.strip():
            raise ValueError("Provider and session token are required")
        now = timezone.now()
        return cls.objects.create(
            user=user,
            provider=provider,
            operation=cls.Operation(operation),
            session_token_digest=token_digest,
            browser_digest=link_digest("browser", browser_token),
            state_digest=link_digest("state", state),
            created_at=now,
            expires_at=now + LINK_ATTEMPT_TTL,
        )

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.expires_at


class ExternalGroup(models.Model):
    provider = models.CharField(
        "сервис",
        max_length=100,
        choices=[("nextcloud", "Nextcloud")],
        default="nextcloud",
    )
    gid = models.CharField(
        "GID",
        max_length=255,
        help_text="Точный ID с учётом регистра, например develop для DEV.",
    )
    is_enabled = models.BooleanField(
        "учитывать в Feature Flags",
        default=False,
        help_text="Отключение сохраняет синхронизацию и сопоставления.",
    )
    feature_groups = models.ManyToManyField(
        "featureflags.FeatureGroup",
        blank=True,
        related_name="external_groups",
        verbose_name="группы таргетирования",
    )

    class Meta:
        ordering = ["provider", "gid"]
        verbose_name = "внешняя группа"
        verbose_name_plural = "внешние группы"
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "gid"], name="unique_external_provider_gid"
            )
        ]

    def __str__(self):
        return f"{self.provider} / {self.gid}"


class ExternalAccountSnapshot(models.Model):
    """Verified profile and credentials separate from Allauth's public data."""

    account = models.OneToOneField(
        "socialaccount.SocialAccount",
        on_delete=models.CASCADE,
        related_name="integration_snapshot",
    )
    groups = models.ManyToManyField(
        ExternalGroup, related_name="snapshots", editable=False
    )
    encrypted_data = models.BinaryField(editable=False)
    synced_at = models.DateTimeField(db_index=True)
    sync_owner = models.UUIDField(null=True, editable=False)
    sync_after = models.DateTimeField(null=True, db_index=True)
    sync_failures = models.PositiveIntegerField(default=0)
    authorization_required = models.BooleanField(default=False)


class PendingRevocation(models.Model):
    """Durable outbox, independent of the deleted SocialAccount and user."""

    encrypted_tokens = models.BinaryField(editable=False)
    next_try = models.DateTimeField(default=timezone.now, db_index=True)
    expires_at = models.DateTimeField(db_index=True)
    attempts = models.PositiveIntegerField(default=0)
