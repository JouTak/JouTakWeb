import base64
import hashlib
import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from accounts.tests.base import APITestCase
from allauth.socialaccount.models import SocialAccount, SocialApp
from core.models import session_token_digest
from cryptography.fernet import Fernet
from django.conf import settings
from django.test import override_settings

from integrations.models import ExternalLinkAttempt, link_digest
from integrations.services.link_attempts import claim_callback
from integrations.services.oidc import browser_cookie_name


@override_settings(
    ALLOWED_HOSTS=["joutak.ru", "testserver"],
    NEXTCLOUD_LINK_ENABLED=True,
    NEXTCLOUD_CLIENT_ID="test-client",
    NEXTCLOUD_CLIENT_SECRET="test-secret",
    NEXTCLOUD_REDIRECT_URI="https://joutak.ru/accounts/oidc/nextcloud/login/callback/",
    INTEGRATIONS_ENCRYPTION_KEY=Fernet.generate_key().decode(),
)
class NextcloudStartTests(APITestCase):
    path = "/integrations/nextcloud/start"

    def setUp(self):
        super().setUp()
        self.token = self.signup_and_auth()["session_token"]

    def start(self, operation="connect", **extra):
        return self.post_json(
            self.path,
            {"operation": operation, **extra},
            secure=True,
            HTTP_HOST="joutak.ru",
            **self.auth_headers(self.token),
        )

    def params(self, response):
        self.assertEqual(response.status_code, 200, response.content)
        return parse_qs(urlsplit(response.json()["authorization_url"]).query)

    @patch("requests.Session.request")
    def test_start_and_claim_without_header(self, network):
        response = self.start()
        params = self.params(response)
        self.assertEqual(set(response.json()), {"authorization_url"})
        self.assertIn("no-store", response["Cache-Control"])
        url = response.json()["authorization_url"]
        self.assertEqual(
            url.split("?")[0], "https://cloud.joutak.ru/apps/oidc/authorize"
        )
        self.assertEqual(params["client_id"], ["test-client"])
        self.assertEqual(params["response_type"], ["code"])
        self.assertEqual(
            params["redirect_uri"], [settings.NEXTCLOUD_REDIRECT_URI]
        )
        self.assertCountEqual(
            params["scope"][0].split(),
            ["openid", "profile", "groups", "offline_access"],
        )
        self.assertEqual(params["code_challenge_method"], ["S256"])
        state = params["state"][0]
        nonce = params["nonce"][0]
        self.assertNotEqual(state, nonce)
        attempt = ExternalLinkAttempt.objects.get()
        self.assertEqual(attempt.state_digest, link_digest("state", state))
        self.assertEqual(
            attempt.session_token_digest, session_token_digest(self.token)
        )
        self.assertEqual(attempt.status, "pending")
        cookie = response.cookies[browser_cookie_name(state)]
        self.assertTrue(cookie["httponly"])
        self.assertTrue(cookie["secure"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertEqual(cookie["path"], "/")
        self.assertFalse(cookie["domain"])
        self.assertEqual(int(cookie["max-age"]), 600)
        self.assertEqual(
            attempt.browser_digest, link_digest("browser", cookie.value)
        )

        claimed = claim_callback(
            provider="nextcloud", state=state, browser_token=cookie.value
        )
        attempt.refresh_from_db()
        self.assertIsNone(attempt.encrypted_oidc_context)
        encrypted = bytes(claimed.encrypted_oidc_context)
        data = json.loads(
            Fernet(settings.INTEGRATIONS_ENCRYPTION_KEY).decrypt(encrypted)
        )
        self.assertEqual(data["attempt_id"], str(attempt.pk))
        self.assertEqual(data["nonce"], nonce)
        verifier = data["code_verifier"]
        self.assertNotIn(verifier.encode(), encrypted)
        self.assertNotIn(nonce.encode(), encrypted)
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        self.assertEqual(params["code_challenge"], [challenge])
        for secret in (
            verifier,
            self.token,
            cookie.value,
            settings.NEXTCLOUD_CLIENT_SECRET,
        ):
            self.assertNotIn(secret, url)
        self.assertFalse(SocialAccount.objects.exists())
        self.assertFalse(
            SocialApp.objects.filter(provider_id="nextcloud").exists()
        )
        network.assert_not_called()

    def test_parallel_tabs_use_distinct_secrets(self):
        first = self.start()
        second = self.start()
        a, b = self.params(first), self.params(second)
        for key in ("state", "nonce", "code_challenge"):
            self.assertNotEqual(a[key], b[key])
        for params in (a, b):
            name = browser_cookie_name(params["state"][0])
            self.assertIn(name, self.client.cookies)

    def test_requires_app_auth(self):
        response = self.post_json(
            self.path,
            {"operation": "connect"},
            secure=True,
            HTTP_HOST="joutak.ru",
        )
        self.assertEqual(response.status_code, 401)
        self.assertFalse(ExternalLinkAttempt.objects.exists())

    def test_rejects_login_and_overrides(self):
        self.assertEqual(self.start("login").status_code, 422)
        for key in (
            "state",
            "scope",
            "redirect_uri",
            "nonce",
            "code_challenge",
        ):
            self.assertEqual(self.start(**{key: "other"}).status_code, 422)
        self.assertFalse(ExternalLinkAttempt.objects.exists())

    def test_unavailable_configuration(self):
        for override in (
            {"NEXTCLOUD_LINK_ENABLED": False},
            {"NEXTCLOUD_CLIENT_SECRET": ""},
            {"NEXTCLOUD_CLIENT_ID": ""},
            {"INTEGRATIONS_ENCRYPTION_KEY": "invalid"},
            {"NEXTCLOUD_REDIRECT_URI": "https://other.example/callback"},
        ):
            with (
                self.subTest(key=next(iter(override))),
                self.settings(**override),
            ):
                response = self.start()
                self.assertEqual(response.status_code, 503)
                self.assertEqual(
                    response.json()["error_code"], "integration_unavailable"
                )
        self.assertFalse(ExternalLinkAttempt.objects.exists())

    def test_operations_respect_existing_account(self):
        for operation in ("replace", "reconnect"):
            self.assertEqual(self.start(operation).status_code, 409)
        self.start()
        user = ExternalLinkAttempt.objects.get().user
        account = SocialAccount.objects.create(
            user=user, provider="nextcloud", uid="old"
        )
        self.assertEqual(self.start().status_code, 409)
        for operation in ("replace", "reconnect"):
            self.assertEqual(self.start(operation).status_code, 200)
        account.refresh_from_db()
        self.assertEqual(account.uid, "old")

    @patch("integrations.services.oidc.MAX_ACTIVE_ATTEMPTS", 1)
    def test_limit(self):
        self.assertEqual(self.start().status_code, 200)
        self.assertEqual(self.start().status_code, 429)
        self.assertEqual(ExternalLinkAttempt.objects.count(), 1)

    def test_rejects_plain_http(self):
        response = self.post_json(
            self.path,
            {"operation": "connect"},
            HTTP_HOST="joutak.ru",
            **self.auth_headers(self.token),
        )
        self.assertEqual(response.status_code, 503)
        self.assertFalse(ExternalLinkAttempt.objects.exists())

    @patch("integrations.services.oidc.OAuth2Client.get_redirect_url")
    def test_attempt_rolled_back_if_url_build_fails(self, build):
        build.side_effect = RuntimeError("simulated URL failure")
        with self.assertRaisesRegex(RuntimeError, "simulated URL failure"):
            self.start()
        self.assertFalse(ExternalLinkAttempt.objects.exists())
