from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django_q.models import Schedule


class Command(BaseCommand):
    def handle(self, *args, **options):
        if (
            Schedule.objects.filter(
                name__in=["nextcloud-revocations", "nextcloud-sync"],
                cluster="integrations",
                next_run__gt=timezone.now() - timedelta(minutes=5),
            )
            .exclude(repeats=0)
            .values("name")
            .distinct()
            .count()
            != 2
        ):
            raise CommandError("Integration schedule missing or stale")
        self.stdout.write("ok")
