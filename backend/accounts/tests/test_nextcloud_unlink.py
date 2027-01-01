import json
from datetime import timedelta
from unittest.mock import Mock, patch

import requests
from accounts.tests.base import APITestCase
from allauth.socialaccount.models import SocialAccount
from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import override_settings
from django.utils import timezone
from django_q.models import Schedule
from featureflags.models import FeatureGroup
from featureflags.services import effective_groups
from integrations.models import ExternalAccountSnapshot, PendingRevocation
from integrations.services.encryption import integration_cipher
from integrations.services.groups import replace_groups
from integrations.tasks import dispatch_revocations


@override_settings(
    NEXTCLOUD_CLIENT_ID="client",
    NEXTCLOUD_CLIENT_SECRET="secret",
    INTEGRATIONS_ENCRYPTION_KEY=Fernet.generate_key(),
)
class NextcloudUnlinkTests(APITestCase):
    path = "/integrations/nextcloud"

    def setUp(self):
        super().setUp()
        signup = self.signup_and_auth()
        self.headers = self.auth_headers(signup["session_token"])
        self.user = get_user_model().objects.get(email=signup["email"])
        self.account = SocialAccount.objects.create(
            user=self.user, provider="nextcloud", uid="alice"
        )
        self.data = {
            "sub": "alice",
            "account_id": self.account.pk,
            "name": "Alice",
            "preferred_username": "a",
            "picture": "https://cloud.joutak.ru/avatar",
            "groups": ["EVENTS"],
            "access_token": "token-A",
            "refresh_token": "token-R",
        }
        self.snapshot = ExternalAccountSnapshot.objects.create(
            account=self.account,
            synced_at=timezone.now(),
            encrypted_data=integration_cipher().encrypt(
                json.dumps(self.data).encode()
            ),
        )
        replace_groups(self.snapshot, self.data["groups"])
        self.group = FeatureGroup.objects.create(name="Organizers", slug="org")
        self.external = self.snapshot.groups.get()
        self.external.is_enabled = True
        self.external.save()
        self.external.feature_groups.add(self.group)
        self.post = self.enterContext(patch("requests.Session.post"))
        self.post.return_value.status_code = 200

    def info(self):
        return self.client.get(self.api(self.path), **self.headers)

    def unlink(self, pk=None):
        return self.post_json(
            self.path + "/unlink",
            {"account_id": pk or self.account.pk},
            **self.headers,
        )

    def test_disabled_group_still_visible_in_cloud(self):
        self.external.is_enabled = False
        self.external.save()
        info = self.info().json()
        self.assertEqual(info["groups"], ["EVENTS"])
        self.assertEqual(info["feature_groups"], [])

    def test_info_and_ttl(self):
        response = self.info()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["groups"], ["EVENTS"])
        self.assertEqual(
            response.json()["feature_groups"],
            [{"slug": "org", "name": "Organizers"}],
        )
        self.assertEqual(response.json()["avatar_url"], self.data["picture"])
        self.assertEqual(response.json()["status"], "fresh")
        self.assertNotIn(b"token-", response.content)
        self.assertIn("no-store", response["Cache-Control"])
        ExternalAccountSnapshot.objects.update(
            synced_at=timezone.now() - timedelta(hours=1)
        )
        self.assertEqual(self.info().json()["status"], "stale")
        self.assertIsNone(self.info().json()["groups"])
        self.assertIsNone(self.info().json()["feature_groups"])

    def test_unlink_preserves_manual_grant(self):
        self.assertEqual(effective_groups(self.user.pk).get(), self.group)
        self.group.members.add(self.user)
        self.assertEqual(self.unlink().status_code, 200)
        self.assertEqual(effective_groups(self.user.pk).get(), self.group)
        self.group.members.remove(self.user)
        self.assertFalse(effective_groups(self.user.pk).exists())

    def test_unlink_then_dispatch(self):
        self.assertTrue(
            Schedule.objects.filter(
                cluster="integrations", name="nextcloud-revocations"
            ).exists()
        )
        self.assertEqual(self.unlink().json()["revocation"], "queued")
        self.assertFalse(self.info().json()["linked"])
        self.assertEqual(self.unlink().json()["revocation"], "unlinked")
        self.post.assert_not_called()
        self.assertFalse(ExternalAccountSnapshot.objects.exists())
        job = PendingRevocation.objects.get()
        self.assertNotIn(b"token-", bytes(job.encrypted_tokens))
        self.assertNotIn(
            b"alice", integration_cipher().decrypt(bytes(job.encrypted_tokens))
        )
        dispatch_revocations()
        self.assertEqual(self.post.call_count, 2)
        for call, kind in zip(
            self.post.call_args_list,
            ["refresh_token", "access_token"],
            strict=True,
        ):
            self.assertEqual(
                call.args[0], "https://cloud.joutak.ru/apps/oidc/revoke"
            )
            self.assertEqual(
                call.kwargs["data"],
                {"token_type_hint": kind, "token": self.data[kind]},
            )
            self.assertFalse(call.kwargs["allow_redirects"])
            self.assertEqual(call.kwargs["auth"], ("client", "secret"))
        self.assertFalse(PendingRevocation.objects.exists())

    def test_unavailable_cloud_and_partial_retry(self):
        self.unlink()
        self.post.side_effect = [
            requests.Timeout(),
            Mock(status_code=503),
            Mock(status_code=200),
            Mock(status_code=503),
            Mock(status_code=200),
        ]
        dispatch_revocations()
        dispatch_revocations()
        self.assertEqual(self.post.call_count, 2)
        self.assertFalse(SocialAccount.objects.exists())
        PendingRevocation.objects.update(next_try=timezone.now())
        dispatch_revocations()
        self.assertEqual(PendingRevocation.objects.get().attempts, 2)
        PendingRevocation.objects.update(next_try=timezone.now())
        dispatch_revocations()
        self.assertEqual(self.post.call_count, 5)
        self.assertEqual(
            self.post.call_args.kwargs["data"]["token"], "token-A"
        )
        self.assertFalse(PendingRevocation.objects.exists())

    def test_stale_tab_and_session_required(self):
        self.assertEqual(self.unlink(self.account.pk + 1).status_code, 409)
        self.assertEqual(self.client.get(self.api(self.path)).status_code, 401)
        self.assertEqual(
            self.post_json(
                self.path + "/unlink", {"account_id": self.account.pk}
            ).status_code,
            401,
        )
        self.assertTrue(SocialAccount.objects.exists())
        self.assertFalse(PendingRevocation.objects.exists())

    def test_missing_key_cannot_block_local_unlink(self):
        with self.settings(INTEGRATIONS_ENCRYPTION_KEY=""):
            self.assertEqual(self.info().json()["status"], "unavailable")
            self.assertEqual(self.unlink().status_code, 200)
            dispatch_revocations()
            self.post.assert_not_called()
        PendingRevocation.objects.update(next_try=timezone.now())
        dispatch_revocations()
        self.assertEqual(self.post.call_count, 2)

    def test_rollback_does_not_revoke(self):
        with transaction.atomic():
            self.account.delete()
            self.assertTrue(PendingRevocation.objects.exists())
            transaction.set_rollback(True)
        self.assertTrue(SocialAccount.objects.exists())
        self.assertFalse(PendingRevocation.objects.exists())

    def test_expired_job_discarded(self):
        self.unlink()
        PendingRevocation.objects.update(expires_at=timezone.now())
        dispatch_revocations()
        self.post.assert_not_called()
        self.assertFalse(PendingRevocation.objects.exists())

    def test_retry_after_and_switch_to_new_account(self):
        self.unlink()
        SocialAccount.objects.create(
            user=self.user, provider="nextcloud", uid="new"
        )
        self.post.return_value = Mock(
            status_code=503, headers={"Retry-After": "600"}
        )
        before = timezone.now()
        dispatch_revocations()
        job = PendingRevocation.objects.get()
        self.assertGreaterEqual(job.next_try, before + timedelta(seconds=600))
        self.assertEqual(self.unlink().status_code, 409)
        self.assertEqual(self.info().json()["sub"], "new")
