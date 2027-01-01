import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import Mock, patch

import requests
from allauth.socialaccount.models import SocialAccount
from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import (
    TestCase,
    TransactionTestCase,
    override_settings,
    skipUnlessDBFeature,
)
from django.utils import timezone
from django_q.models import Schedule
from integrations.models import ExternalAccountSnapshot, PendingRevocation
from integrations.services.encryption import integration_cipher
from integrations.services.groups import replace_groups
from integrations.services.sync import sync_nextcloud
from integrations.tasks import dispatch_sync

CONFIG = {
    "NEXTCLOUD_LINK_ENABLED": True,
    "NEXTCLOUD_CLIENT_ID": "client",
    "NEXTCLOUD_CLIENT_SECRET": "secret",
    "INTEGRATIONS_ENCRYPTION_KEY": Fernet.generate_key(),
}


def reply(status=200, **payload):
    response = Mock(status_code=status)
    response.json.return_value = payload
    return response


def rotation():
    return reply(
        access_token="new-access",
        refresh_token="new-refresh",
        expires_in=900,
        token_type="Bearer",
    )


class SyncFixture:
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user(username="alice")
        self.account = SocialAccount.objects.create(
            user=self.user, provider="nextcloud", uid="cloud"
        )
        self.last = timezone.now() - timedelta(minutes=20)
        self.data = {
            "account_id": self.account.pk,
            "sub": "cloud",
            "groups": ["old"],
            "picture": "old",
            "access_token": "old-access",
            "refresh_token": "old-refresh",
            "expires_at": (self.last + timedelta(minutes=15)).isoformat(),
        }
        self.snapshot = ExternalAccountSnapshot.objects.create(
            account=self.account,
            synced_at=self.last,
            encrypted_data=self.encrypt(),
        )
        replace_groups(self.snapshot, self.data["groups"])
        self.http = self.enterContext(patch("requests.Session.request"))
        self.queue = self.enterContext(patch("integrations.tasks.async_task"))

    def encrypt(self):
        return integration_cipher().encrypt(json.dumps(self.data).encode())

    def active(self):
        self.data["expires_at"] = (
            timezone.now() + timedelta(minutes=5)
        ).isoformat()
        self.snapshot.encrypted_data = self.encrypt()
        self.snapshot.save()

    def read(self):
        self.snapshot.refresh_from_db()
        return json.loads(
            integration_cipher().decrypt(bytes(self.snapshot.encrypted_data))
        )

    def dispatch(self):
        self.queue.reset_mock()
        dispatch_sync()
        self.queue.assert_called_once()
        self.assertEqual(
            self.queue.call_args.kwargs, {"cluster": "integrations"}
        )
        return self.queue.call_args.args[1:]

    def run_once(self):
        sync_nextcloud(*self.dispatch())


@override_settings(**CONFIG)
class SyncTests(SyncFixture, TestCase):
    def test_schedule_and_live_access(self):
        self.assertTrue(
            Schedule.objects.filter(
                name="nextcloud-sync", cluster="integrations", minutes=1
            ).exists()
        )
        self.active()
        self.http.return_value = reply(
            sub="cloud", groups=["EVENTS", "develop"], name="Updated"
        )
        self.run_once()
        self.assertEqual(self.http.call_count, 1)
        self.assertEqual(self.http.call_args.args[0], "GET")
        result = self.read()
        self.assertEqual(result["name"], "Updated")
        self.assertNotIn("picture", result)
        self.assertEqual(result["groups"], ["EVENTS", "develop"])
        self.assertCountEqual(
            self.snapshot.groups.values_list("gid", flat=True),
            result["groups"],
        )
        self.queue.reset_mock()
        dispatch_sync()
        self.queue.assert_not_called()

    def test_rotation_saved_before_failed_userinfo(self):
        def fetch(method, url, **kwargs):
            self.assertFalse(kwargs["allow_redirects"])
            if method == "POST":
                self.assertEqual(kwargs["auth"], ("client", "secret"))
                self.assertEqual(
                    kwargs["data"],
                    {
                        "grant_type": "refresh_token",
                        "refresh_token": "old-refresh",
                    },
                )
                return rotation()
            self.assertEqual(self.read()["refresh_token"], "new-refresh")
            self.assertEqual(
                kwargs["headers"]["Authorization"], "Bearer new-access"
            )
            raise requests.Timeout

        self.http.side_effect = fetch
        self.run_once()
        self.assertEqual(self.read()["groups"], ["old"])
        self.assertEqual(self.snapshot.groups.get().gid, "old")
        self.assertEqual(self.snapshot.synced_at, self.last)
        self.assertEqual(self.snapshot.sync_failures, 1)
        self.assertGreater(self.snapshot.sync_after, timezone.now())
        self.snapshot.sync_after = timezone.now()
        self.snapshot.save()
        self.http.side_effect = None
        self.http.return_value = reply(sub="cloud", groups=[])
        self.run_once()
        self.assertEqual(self.read()["groups"], [])
        self.assertFalse(self.snapshot.groups.exists())
        self.assertEqual(self.http.call_count, 3)
        self.assertEqual(self.snapshot.sync_failures, 0)

    def test_401_refresh_once_and_optional_refresh_field(self):
        self.active()
        self.http.side_effect = [
            reply(401),
            reply(access_token="new", expires_in=900, token_type="bearer"),
            reply(sub="cloud", groups=[]),
        ]
        self.run_once()
        self.assertEqual(self.read()["refresh_token"], "old-refresh")
        self.assertEqual(self.http.call_count, 3)

    def test_rejected_grant_disables_sync(self):
        self.http.return_value = reply(400, error="invalid_grant")
        self.run_once()
        self.snapshot.refresh_from_db()
        self.assertTrue(self.snapshot.authorization_required)
        self.assertFalse(self.snapshot.groups.exists())
        self.assertFalse(self.snapshot.encrypted_data)
        self.assertTrue(SocialAccount.objects.exists())
        self.queue.reset_mock()
        dispatch_sync()
        self.queue.assert_not_called()

    def test_bad_client_does_not_revoke_user(self):
        self.http.return_value = reply(401, error="invalid_client")
        self.run_once()
        self.assertEqual(self.read(), self.data)
        self.assertFalse(self.snapshot.authorization_required)

    def test_wrong_sub_or_missing_groups_never_renews_ttl(self):
        self.active()
        for response in [
            reply(sub="other", groups=[]),
            reply(sub="cloud"),
            reply(503),
        ]:
            self.http.return_value = response
            ExternalAccountSnapshot.objects.update(sync_after=None)
            self.run_once()
            self.assertEqual(self.read(), self.data)
            self.assertEqual(self.snapshot.synced_at, self.last)

    def test_unlink_during_rotation_revokes_late_pair(self):
        def unlink(*args, **kwargs):
            self.account.delete()
            return rotation()

        self.http.side_effect = unlink
        self.run_once()
        self.assertFalse(ExternalAccountSnapshot.objects.exists())
        self.assertEqual(PendingRevocation.objects.count(), 2)
        newest = PendingRevocation.objects.latest("pk")
        tokens = json.loads(
            integration_cipher().decrypt(bytes(newest.encrypted_tokens))
        )
        self.assertEqual(tokens["refresh_token"], "new-refresh")

    def test_reconnect_during_io_supersedes_old_worker(self):
        def reconnect(*args, **kwargs):
            ExternalAccountSnapshot.objects.update(
                sync_owner=None, sync_after=None, synced_at=timezone.now()
            )
            return reply(400, error="invalid_grant")

        self.http.side_effect = reconnect
        self.run_once()
        self.assertEqual(self.read(), self.data)
        self.assertFalse(self.snapshot.authorization_required)

    def test_failed_worker_replaced_and_stale_ticket_ignored(self):
        stale = self.dispatch()
        ExternalAccountSnapshot.objects.update(sync_after=timezone.now())
        self.dispatch()
        sync_nextcloud(*stale)
        self.http.assert_not_called()

    def test_ten_minute_boundary(self):
        clock = self.last + timedelta(minutes=10)
        with patch("integrations.tasks.timezone.now") as now:
            now.return_value = clock - timedelta(microseconds=1)
            dispatch_sync()
            self.queue.assert_not_called()
            now.return_value = clock
            self.dispatch()
            dispatch_sync()
            self.queue.assert_called_once()

    def test_no_key_no_io(self):
        with self.settings(INTEGRATIONS_ENCRYPTION_KEY=""):
            dispatch_sync()
        self.queue.assert_not_called()
        self.http.assert_not_called()


@override_settings(**CONFIG)
class ConcurrentSyncTests(SyncFixture, TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_two_workers_rotate_only_once(self):
        job = self.dispatch()
        ready = Barrier(2, timeout=10)
        self.http.side_effect = [
            rotation(),
            reply(sub="cloud", groups=["new"]),
        ]

        def run():
            try:
                connection.ensure_connection()
                ready.wait()
                sync_nextcloud(*job)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(run) for _ in range(2)]
            for future in futures:
                future.result(timeout=15)
        self.assertEqual(
            [call.args[0] for call in self.http.call_args_list],
            ["POST", "GET"],
        )
        self.assertEqual(self.read()["refresh_token"], "new-refresh")
        self.assertEqual(self.read()["groups"], ["new"])
