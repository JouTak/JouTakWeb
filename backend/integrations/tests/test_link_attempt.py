from datetime import timedelta
from unittest.mock import patch

from allauth.socialaccount.models import SocialAccount
from core.models import session_token_digest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase

from integrations.models import ExternalLinkAttempt


class ExternalLinkAttemptTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(username="alice")

    def start(self, **overrides):
        options = {
            "user": self.user,
            "provider": "nextcloud",
            "operation": ExternalLinkAttempt.Operation.CONNECT,
            "session_token": "app-session",
            "browser_token": "browser-cookie",
            "state": "oauth-state",
        }
        return ExternalLinkAttempt.start(**(options | overrides))

    def test_start_keeps_only_digests_and_does_not_link_account(self):
        attempt = self.start(browser_token="same-value", state="same-value")
        attempt.refresh_from_db()
        self.assertEqual(attempt.user, self.user)
        self.assertEqual(attempt.provider, "nextcloud")
        self.assertEqual(attempt.status, ExternalLinkAttempt.Status.PENDING)
        self.assertEqual(
            attempt.session_token_digest, session_token_digest("app-session")
        )
        self.assertNotEqual(attempt.browser_digest, attempt.state_digest)
        row = ExternalLinkAttempt.objects.values().get()
        self.assertNotIn("same-value", row.values())
        self.assertNotIn("app-session", row.values())
        self.assertFalse(SocialAccount.objects.exists())

    def test_parallel_tabs_have_independent_attempts(self):
        first = self.start()
        second = self.start(state="other-state")
        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(first.browser_digest, second.browser_digest)
        self.assertNotEqual(first.state_digest, second.state_digest)

    def test_duplicate_state_is_rejected_even_in_another_browser(self):
        self.start()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.start(browser_token="another-cookie")

    def test_missing_binding_or_unknown_operation_is_rejected(self):
        for field in ("session_token", "browser_token", "state", "provider"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.start(**{field: " "})
        with self.assertRaises(ValueError):
            self.start(operation="login")
        self.assertFalse(ExternalLinkAttempt.objects.exists())

    def test_expiry_boundary(self):
        attempt = self.start()
        deadline = attempt.created_at + timedelta(minutes=10)
        with patch("integrations.models.timezone.now") as now:
            now.return_value = deadline - timedelta(microseconds=1)
            self.assertFalse(attempt.is_expired)
            now.return_value = deadline
            self.assertTrue(attempt.is_expired)

    def test_database_rejects_invalid_lifetime_or_empty_binding(self):
        attempt = self.start()
        for change in (
            {"expires_at": attempt.created_at},
            {"state_digest": ""},
        ):
            with (
                self.subTest(change=change),
                self.assertRaises(IntegrityError),
                transaction.atomic(),
            ):
                ExternalLinkAttempt.objects.filter(pk=attempt.pk).update(
                    **change
                )

    def test_deleting_user_removes_attempts(self):
        self.start()
        self.user.delete()
        self.assertFalse(ExternalLinkAttempt.objects.exists())
