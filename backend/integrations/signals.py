from django.db.models.signals import pre_delete
from django.dispatch import receiver

from integrations.models import ExternalAccountSnapshot
from integrations.services.revocation import enqueue_revocation


@receiver(pre_delete, sender=ExternalAccountSnapshot)
def revoke_on_delete(sender, instance, **kwargs):
    if instance.account.provider == "nextcloud":
        # Django may have collected this instance before a concurrent rotation.
        current = (
            sender.objects.select_for_update()
            .filter(pk=instance.pk)
            .values_list("encrypted_data", flat=True)
            .first()
        )
        enqueue_revocation(current)
