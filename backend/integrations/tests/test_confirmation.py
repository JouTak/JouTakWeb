import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from accounts.api.errors import StructuredHttpError
from allauth.socialaccount.models import SocialAccount
from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.test import (
    Client,
    RequestFactory,
    TestCase,
    TransactionTestCase,
    override_settings,
    skipUnlessDBFeature,
)
from django.utils import timezone

from integrations.models import ExternalAccountSnapshot
from integrations.services import link_attempts as links
from integrations.services.confirmation import confirm
from integrations.services.encryption import integration_cipher
from integrations.services.oidc import browser_cookie_name


class UniqueLinkTests(TestCase):
    def test_direct_writes_enforce_both_directions_only_for_cloud(self):
        alice = get_user_model().objects.create_user(username="alice")
        bob = get_user_model().objects.create_user(username="bob")
        SocialAccount.objects.create(
            user=alice, provider="nextcloud", uid="one"
        )
        for user, uid in [(alice, "two"), (bob, "one")]:
            with self.assertRaises(IntegrityError), transaction.atomic():
                SocialAccount.objects.create(
                    user=user, provider="nextcloud", uid=uid
                )
        for uid in ("one", "two"):
            SocialAccount.objects.create(user=alice, provider="other", uid=uid)


@skipUnlessDBFeature("has_select_for_update")
@override_settings(
    NEXTCLOUD_LINK_ENABLED=True,
    INTEGRATIONS_ENCRYPTION_KEY=Fernet.generate_key(),
)
class ConcurrentConfirmationTests(TransactionTestCase):
    def prepare(self, user, state, sub):
        client = Client()
        client.force_login(user)
        token = client.session.session_key
        attempt, browser = links.start_attempt(
            user=user,
            provider="nextcloud",
            operation=links.Operation.CONNECT,
            session_token=token,
            state=state,
        )
        links.claim_callback(
            provider="nextcloud", state=state, browser_token=browser
        )
        data = {
            "sub": sub,
            "groups": [],
            "previous_account": None,
            "attempt_id": str(attempt.pk),
            "issued_at": timezone.now().isoformat(),
            "expires_at": attempt.expires_at.isoformat(),
        }
        links.await_confirmation(
            attempt_id=attempt.pk,
            browser_token=browser,
            encrypted_result=integration_cipher().encrypt(
                json.dumps(data).encode()
            ),
        )
        request = RequestFactory().post(
            "/", HTTP_X_SESSION_TOKEN=token, secure=True
        )
        request.auth = user
        request.COOKIES[browser_cookie_name(state)] = browser
        return request, attempt.pk

    def race(self, first, second):
        ready = Barrier(2, timeout=10)

        def run(args):
            try:
                connection.ensure_connection()
                ready.wait()
                confirm(*args)
                return 200
            except StructuredHttpError as exc:
                return exc.status_code
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(
                pool.map(run, [first, second], timeout=20), [200, 409]
            )
        self.assertEqual(SocialAccount.objects.count(), 1)
        self.assertEqual(ExternalAccountSnapshot.objects.count(), 1)

    def test_one_user_two_cloud_accounts(self):
        alice = get_user_model().objects.create_user(username="alice")
        self.race(
            self.prepare(alice, "a", "one"), self.prepare(alice, "b", "two")
        )

    def test_two_users_one_cloud_account(self):
        alice = get_user_model().objects.create_user(username="alice")
        bob = get_user_model().objects.create_user(username="bob")
        self.race(
            self.prepare(alice, "a", "one"), self.prepare(bob, "b", "one")
        )
