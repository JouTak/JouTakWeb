from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django_q.brokers import get_broker
from django_q.conf import Conf
from django_q.models import Schedule
from django_q.status import Stat


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument(
            "--live",
            action="store_true",
            help="Also verify the local Redis broker and worker heartbeat.",
        )

    def handle(self, *args, **options):
        if options.get("live"):
            if (
                Conf.CLUSTER_NAME != "integrations"
                or Conf.ORM
                or not Conf.REDIS
            ):
                raise CommandError("Expected integrations cluster on Redis")
            # Redis is optional outside the local development environment.
            from redis.exceptions import RedisError  # noqa: PLC0415

            try:
                broker = get_broker()
                if not broker.ping():
                    raise CommandError("Redis unavailable")
                workers = sum(
                    len(stat.workers)
                    for stat in Stat.get_all(broker)
                    if stat.status in (Conf.IDLE, Conf.WORKING)
                )
                queued = broker.queue_size()
            except RedisError as exc:
                raise CommandError("Redis unavailable") from exc
            if not workers:
                raise CommandError("No active integration workers")
            self.stdout.write(
                f"Redis OK, workers={workers}, queued={queued}"
            )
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
