from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django_q.conf import Conf
from redis.exceptions import ConnectionError as RedisConnectionError

from integrations.management.commands import check_integration_worker as check


class WorkerCheckTests(TestCase):
    def setUp(self):
        self.out = StringIO()
        self.broker = self.enterContext(
            patch.object(check, "get_broker")
        ).return_value
        self.stats = self.enterContext(patch.object(check.Stat, "get_all"))
        self.enterContext(
            patch.multiple(
                Conf,
                CLUSTER_NAME="integrations",
                ORM=None,
                REDIS={"unix_socket_path": "example.sock"},
            )
        )

    def run_check(self):
        call_command("check_integration_worker", live=True, stdout=self.out)

    def test_schedule_only_does_not_require_redis(self):
        call_command("check_integration_worker", stdout=self.out)
        self.broker.ping.assert_not_called()

    def test_live(self):
        self.broker.queue_size.return_value = 0
        self.stats.return_value = [
            SimpleNamespace(status=Conf.IDLE, workers=[10, 11]),
            SimpleNamespace(status=Conf.STOPPING, workers=[12]),
        ]
        self.run_check()
        self.assertIn("workers=2, queued=0", self.out.getvalue())

    def test_no_heartbeat(self):
        self.stats.return_value = []
        with self.assertRaisesMessage(CommandError, "No active"):
            self.run_check()

    def test_unreachable(self):
        self.broker.ping.side_effect = RedisConnectionError()
        with self.assertRaisesMessage(CommandError, "Redis unavailable"):
            self.run_check()
