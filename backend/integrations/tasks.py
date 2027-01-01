import logging
import time
from uuid import uuid4

from django.db import transaction
from django.utils import timezone
from django_q.tasks import async_task

from integrations.models import ExternalLinkAttempt, PendingRevocation
from integrations.services import sync
from integrations.services.revocation import deliver, enqueue_revocation

logger = logging.getLogger(__name__)


def dispatch_revocations():
    deadline = time.monotonic() + 35
    now = timezone.now()
    # Only expired unconfirmed results can still contain OAuth credentials.
    with transaction.atomic():
        expired = list(
            ExternalLinkAttempt.objects.select_for_update()
            .filter(provider="nextcloud", expires_at__lte=now)
            .order_by("expires_at")[:100]
        )
        for attempt in expired:
            enqueue_revocation(attempt.encrypted_result)
        ExternalLinkAttempt.objects.filter(
            pk__in=[a.pk for a in expired]
        ).delete()
    count, _ = PendingRevocation.objects.filter(expires_at__lte=now).delete()
    if count:
        logger.warning("nextcloud.revocation.expired", extra={"count": count})
    jobs = (
        PendingRevocation.objects.filter(next_try__lte=now)
        .order_by("next_try")
        .values_list("pk", flat=True)[:100]
    )
    for job_id in list(jobs):
        if time.monotonic() >= deadline:
            break
        deliver(job_id)


def dispatch_sync():
    if not sync.enabled():
        return
    now = timezone.now()
    candidates = (
        sync.due(now)
        .filter(account__provider="nextcloud")
        .order_by("synced_at")
        .values_list("pk", flat=True)[:500]
    )
    for pk in list(candidates):
        ticket = uuid4()
        if (
            sync.due(now)
            .filter(pk=pk)
            .update(sync_owner=ticket, sync_after=now + sync.LEASE)
        ):
            async_task(
                "integrations.services.sync.sync_nextcloud",
                pk,
                str(ticket),
                cluster="integrations",
            )
