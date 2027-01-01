from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from allauth.socialaccount.models import SocialAccount
from core.models import UserSessionMeta
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone

from integrations.models import ExternalLinkAttempt
from integrations.services import link_attempts as links
from integrations.services.link_attempts import InvalidLinkAttemptError


class AttemptFixture:
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user(username="alice")
        self.client.force_login(self.user)
        self.token = self.client.session.session_key

    def start(self, operation=links.Operation.CONNECT, state="state"):
        self.attempt, browser = links.start_attempt(
            user=self.user,
            provider="nextcloud",
            operation=operation,
            session_token=self.token,
            state=state,
        )
        self.callback = {
            "provider": "nextcloud",
            "state": state,
            "browser_token": browser,
        }
        self.owner = {
            "attempt_id": self.attempt.pk,
            "browser_token": browser,
            "session_token": self.token,
            "user": self.user,
        }
        self.result = {"attempt_id": self.attempt.pk, "browser_token": browser}

    def assert_status(self, status):
        self.attempt.refresh_from_db()
        self.assertEqual(self.attempt.status, status)


class LinkAttemptServiceTests(AttemptFixture, TestCase):
    def test_callback_requires_correct_provider_state_and_browser(self):
        self.start()
        for change in (
            {"provider": "other"},
            {"state": "wrong"},
            {"state": ""},
            {"browser_token": ""},
            {"browser_token": "wrong"},
        ):
            with (
                self.subTest(change=change),
                self.assertRaises(InvalidLinkAttemptError),
            ):
                links.claim_callback(**(self.callback | change))
        self.assert_status(links.Status.PENDING)
        links.claim_callback(**self.callback)
        with self.assertRaises(InvalidLinkAttemptError):
            links.claim_callback(**self.callback)
        self.assert_status(links.Status.PROCESSING)

    def test_independent_browser_secrets_per_attempt(self):
        self.start()
        first = self.callback
        self.start(state="second")
        self.assertNotEqual(
            first["browser_token"], self.callback["browser_token"]
        )
        links.claim_callback(**self.callback)
        links.claim_callback(**first)

    def test_expired_attempt(self):
        self.start()
        ExternalLinkAttempt.objects.filter(pk=self.attempt.pk).update(
            expires_at=timezone.now()
        )
        with self.assertRaises(InvalidLinkAttemptError):
            links.claim_callback(**self.callback)

    def test_session_deleted_before_callback(self):
        self.start()
        Session.objects.filter(session_key=self.token).delete()
        with self.assertRaises(InvalidLinkAttemptError):
            links.claim_callback(**self.callback)

    def test_password_change_invalidates_attempt(self):
        self.start()
        self.user.set_unusable_password()
        self.user.save()
        with self.assertRaises(InvalidLinkAttemptError):
            links.claim_callback(**self.callback)

    def test_cancel_during_provider_io(self):
        self.start()
        links.claim_callback(**self.callback)
        links.cancel_attempt(**self.owner)
        with self.assertRaises(InvalidLinkAttemptError):
            links.await_confirmation(**self.result)
        self.assert_status(links.Status.CANCELLED)

    def test_failed_callback_cannot_be_reused(self):
        self.start()
        links.claim_callback(**self.callback)
        links.fail_attempt(attempt_id=self.attempt.pk)
        with self.assertRaises(InvalidLinkAttemptError):
            links.claim_callback(**self.callback)
        self.assert_status(links.Status.FAILED)

    def test_confirm_requires_original_user_session_and_browser(self):
        self.start()
        links.claim_callback(**self.callback)
        links.await_confirmation(**self.result)
        other = get_user_model().objects.create_user(username="bob")
        for change in (
            {"user": other},
            {"session_token": "other"},
            {"browser_token": "other"},
        ):
            with (
                self.subTest(change=change),
                self.assertRaises(InvalidLinkAttemptError),
                links.confirm_attempt(**(self.owner | change)),
            ):
                self.fail("invalid confirmation")
        UserSessionMeta.objects.filter(user=self.user).update(
            revoked_at=timezone.now()
        )
        with (
            self.assertRaises(InvalidLinkAttemptError),
            links.confirm_attempt(**self.owner),
        ):
            self.fail("revoked session")
        self.assert_status(links.Status.AWAITING_CONFIRMATION)

    def test_replacement_rolls_back_if_write_fails(self):
        account = SocialAccount.objects.create(
            user=self.user, provider="nextcloud", uid="old"
        )
        self.start(links.Operation.REPLACE)
        links.claim_callback(**self.callback)
        links.await_confirmation(**self.result)
        with (
            self.assertRaises(RuntimeError),
            links.confirm_attempt(**self.owner),
        ):
            SocialAccount.objects.filter(pk=account.pk).update(uid="new")
            raise RuntimeError("simulated failure")
        account.refresh_from_db()
        self.assertEqual(account.uid, "old")
        self.assert_status(links.Status.AWAITING_CONFIRMATION)
        with links.confirm_attempt(**self.owner):
            SocialAccount.objects.filter(pk=account.pk).update(uid="new")
        self.assert_status(links.Status.COMPLETED)
        with (
            self.assertRaises(InvalidLinkAttemptError),
            links.confirm_attempt(**self.owner),
        ):
            self.fail("duplicate confirmation")

    def test_reconnect_only_same_identity(self):
        account = SocialAccount.objects.create(
            user=self.user, provider="nextcloud", uid="original"
        )
        self.start(links.Operation.RECONNECT)
        links.claim_callback(**self.callback)
        with self.assertRaises(InvalidLinkAttemptError):
            links.await_confirmation(**self.result)
        with (
            self.assertRaises(InvalidLinkAttemptError),
            links.reconnect_attempt(**self.result, verified_sub="other"),
        ):
            self.fail("different identity")
        with links.reconnect_attempt(
            **self.result, verified_sub="original"
        ) as linked:
            self.assertEqual(linked, account)
        self.assert_status(links.Status.COMPLETED)


class CallbackTransactionTests(AttemptFixture, TransactionTestCase):
    def test_claim_must_commit_before_provider_io(self):
        self.start()
        with self.assertRaises(RuntimeError), transaction.atomic():
            links.claim_callback(**self.callback)
        self.assert_status(links.Status.PENDING)

    @skipUnlessDBFeature("has_select_for_update")
    def test_two_connections_only_one_claims_callback(self):
        self.start()
        ready = Barrier(2, timeout=10)

        def claim():
            try:
                connection.ensure_connection()
                ready.wait()
                links.claim_callback(**self.callback)
                return "claimed"
            except InvalidLinkAttemptError:
                return "rejected"
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(claim) for _ in range(2)]
            self.assertCountEqual(
                [r.result(timeout=15) for r in results],
                ["claimed", "rejected"],
            )
        self.assert_status(links.Status.PROCESSING)
