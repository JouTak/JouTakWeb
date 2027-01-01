from accounts.tests.base import APITestCase
from core.models import UserSessionMeta
from django.contrib.auth import get_user_model
from django.utils import timezone
from integrations.services import link_attempts as links


class LinkAttemptSessionTests(APITestCase):
    def setUp(self):
        super().setUp()
        signup = self.signup_and_auth()
        self.user = get_user_model().objects.get(email=signup["email"])
        self.token = signup["session_token"]
        self.attempt, self.browser = links.start_attempt(
            user=self.user,
            session_token=self.token,
            provider="nextcloud",
            operation=links.Operation.CONNECT,
            state="from-allauth",
        )

    def claim(self):
        # A browser callback carries no X-Session-Token.
        return links.claim_callback(
            provider="nextcloud",
            state="from-allauth",
            browser_token=self.browser,
        )

    def test_headless_session_survives_callback_without_header(self):
        self.assertEqual(self.claim().pk, self.attempt.pk)
        links.await_confirmation(
            attempt_id=self.attempt.pk, browser_token=self.browser
        )
        with links.confirm_attempt(
            attempt_id=self.attempt.pk,
            browser_token=self.browser,
            session_token=self.token,
            user=self.user,
        ) as attempt:
            self.assertEqual(attempt.user_id, self.user.pk)

    def test_revoked_headless_session_cannot_claim_callback(self):
        UserSessionMeta.objects.filter(user=self.user).update(
            revoked_at=timezone.now()
        )
        with self.assertRaises(links.InvalidLinkAttemptError):
            self.claim()
