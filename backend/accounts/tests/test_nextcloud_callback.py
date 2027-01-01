import base64
import hashlib
import json
import time
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import jwt
import requests
from accounts.tests.base import APITestCase
from allauth.socialaccount.models import SocialAccount, SocialToken
from core.models import UserSessionMeta
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone
from integrations.models import ExternalAccountSnapshot, ExternalLinkAttempt
from integrations.nextcloud import NEXTCLOUD_ISSUER
from integrations.services.oidc import CALLBACK_PATH, browser_cookie_name


@override_settings(
    ALLOWED_HOSTS=["joutak.ru", "testserver"],
    NEXTCLOUD_LINK_ENABLED=True,
    NEXTCLOUD_CLIENT_ID="test-client",
    NEXTCLOUD_CLIENT_SECRET="test-secret",
    NEXTCLOUD_REDIRECT_URI="https://joutak.ru" + CALLBACK_PATH,
    INTEGRATIONS_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    FRONTEND_BASE_URL="https://joutak.ru",
)
class NextcloudCallbackTests(APITestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.key = rsa.generate_private_key(
            public_exponent=65537, key_size=2048
        )
        cls.jwk = json.loads(
            jwt.algorithms.RSAAlgorithm.to_jwk(cls.key.public_key())
        )
        cls.jwk.update(kid="cloud", alg="RS256", use="sig")

    def setUp(self):
        super().setUp()
        signup = self.signup_and_auth()
        self.user = get_user_model().objects.get(email=signup["email"])
        self.headers = self.auth_headers(signup["session_token"])
        self.http = self.enterContext(patch("requests.Session.request"))
        self.http.side_effect = self.respond
        self.info = {
            "sub": "nc-1",
            "groups": ["develop", "EVENTS"],
            "name": "Alice",
            "preferred_username": "alice",
            "picture": "https://cloud.joutak.ru/avatar",
        }
        self.jwks = {"keys": [self.jwk]}
        self.cipher = Fernet(settings.INTEGRATIONS_ENCRYPTION_KEY)

    def start(self, operation="connect"):
        response = self.post_json(
            "/integrations/nextcloud/start",
            {"operation": operation},
            secure=True,
            HTTP_HOST="joutak.ru",
            **self.headers,
        )
        self.assertEqual(response.status_code, 200, response.content)
        query = parse_qs(urlsplit(response.json()["authorization_url"]).query)
        self.state = query["state"][0]
        self.challenge = query["code_challenge"][0]
        now = int(time.time())
        self.claims = {
            "iss": NEXTCLOUD_ISSUER,
            "sub": "nc-1",
            "aud": "test-client",
            "iat": now,
            "exp": now + 900,
            "nonce": query["nonce"][0],
        }
        self.tokens = {
            "access_token": "access-only",
            "refresh_token": "refresh-only",
            "expires_in": 900,
            "token_type": "Bearer",
            "id_token": self.sign(),
        }

    def sign(self, kid="cloud"):
        return jwt.encode(
            self.claims, self.key, algorithm="RS256", headers={"kid": kid}
        )

    def respond(self, method, url, **kwargs):
        self.assertFalse(kwargs["allow_redirects"])
        self.assertTrue(kwargs["timeout"])
        base = NEXTCLOUD_ISSUER + "/apps/oidc/"
        if url == base + "token":
            self.assertEqual(method, "POST")
            self.assertEqual(kwargs["auth"], ("test-client", "test-secret"))
            data = kwargs["data"]
            self.assertEqual(data["code"], "single-use")
            self.assertEqual(
                data["redirect_uri"], settings.NEXTCLOUD_REDIRECT_URI
            )
            digest = hashlib.sha256(data["code_verifier"].encode()).digest()
            self.assertEqual(
                base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
                self.challenge,
            )
            body = self.tokens
        elif url == base + "jwks":
            self.assertEqual(method, "GET")
            body = self.jwks
        else:
            self.assertEqual(url, base + "userinfo")
            self.assertEqual(
                kwargs["headers"]["Authorization"], "Bearer access-only"
            )
            body = self.info
        response = Mock(status_code=200)
        response.json.return_value = body
        return response

    def callback(self, expected="error", **params):
        response = self.client.get(
            CALLBACK_PATH,
            {"state": self.state, "code": "single-use", **params},
            secure=True,
            HTTP_HOST="joutak.ru",
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertTrue(response.wsgi_request.user.is_anonymous)
        url = urlsplit(response.url)
        self.assertEqual(
            (url.scheme, url.netloc, url.path, url.fragment),
            ("https", "joutak.ru", "/account/security", "linked"),
        )
        query = {"link": [expected]}
        if expected == "confirm":
            query["attempt"] = [str(self.attempt().pk)]
        self.assertEqual(parse_qs(url.query), query)

    def attempt(self):
        return ExternalLinkAttempt.objects.get()

    def test_verified_result_is_pending_and_cannot_be_replayed(self):
        self.start()
        self.callback("confirm", iss=NEXTCLOUD_ISSUER)
        attempt = self.attempt()
        self.assertEqual(attempt.status, "awaiting_confirmation")
        self.assertIsNone(attempt.encrypted_oidc_context)
        encrypted = bytes(attempt.encrypted_result)
        self.assertNotIn(b"access-only", encrypted)
        result = json.loads(self.cipher.decrypt(encrypted))
        self.assertEqual(result["sub"], "nc-1")
        self.assertEqual(result["groups"], ["develop", "EVENTS"])
        self.assertEqual(result["refresh_token"], "refresh-only")
        self.assertNotIn("id_token", result)
        self.callback()
        self.assertEqual(self.http.call_count, 3)
        self.assertFalse(SocialToken.objects.exists())
        self.assertFalse(SocialAccount.objects.exists())

    def test_tampered_payload_fails_before_userinfo(self):
        self.start()
        original = self.tokens["id_token"]
        self.claims["sub"] = "changed"
        parts = self.sign().split(".")
        parts[2] = original.split(".")[2]
        self.tokens["id_token"] = ".".join(parts)
        self.callback()
        self.assertEqual(self.http.call_count, 2)
        self.assertEqual(self.attempt().status, "failed")
        self.assertIsNone(self.attempt().encrypted_result)

    def test_unknown_key(self):
        self.start()
        self.tokens["id_token"] = self.sign("not-in-jwks")
        self.callback()
        self.assertEqual(self.http.call_count, 2)

    def test_missing_cookie_revocation_wrong_state_and_duplicate_code(self):
        self.start()
        self.callback(state="incorrect")
        self.callback(iss="https://other.example")
        self.callback(code=["one", "two"])
        cookie = self.client.cookies.pop(browser_cookie_name(self.state))
        self.callback()
        self.client.cookies[cookie.key] = cookie.value
        UserSessionMeta.objects.filter(user=self.user).update(
            revoked_at=timezone.now()
        )
        self.callback()
        self.http.assert_not_called()

    def test_denial(self):
        self.start()
        self.callback(error="access_denied", code="")
        self.http.assert_not_called()
        self.assertEqual(self.attempt().status, "cancelled")

    def test_missing_refresh_token(self):
        self.start()
        del self.tokens["refresh_token"]
        self.callback()
        self.assertEqual(self.http.call_count, 1)

    def test_ambiguous_signing_key(self):
        self.start()
        self.jwks["keys"].append(dict(self.jwk))
        self.callback()
        self.assertEqual(self.http.call_count, 2)

    def test_missing_nonce(self):
        self.start()
        del self.claims["nonce"]
        self.tokens["id_token"] = self.sign()
        self.callback()
        self.assertEqual(self.http.call_count, 2)

    def test_valid_access_token_hash_and_rotating_keys(self):
        self.start()
        self.jwks["keys"].insert(0, {**self.jwk, "kid": "old"})
        digest = hashlib.sha256(b"access-only").digest()
        self.claims["at_hash"] = (
            base64.urlsafe_b64encode(digest[:16]).rstrip(b"=").decode()
        )
        self.tokens["id_token"] = self.sign()
        self.callback("confirm")

    def test_network_failure(self):
        self.start()
        self.http.side_effect = requests.Timeout()
        self.callback()
        self.assertEqual(self.attempt().status, "failed")

    def test_invalid_groups_preserve_previous_link(self):
        account = SocialAccount.objects.create(
            user=self.user, provider="nextcloud", uid="old"
        )
        self.start("replace")
        del self.info["groups"]
        self.callback()
        self.assertEqual(self.attempt().status, "failed")
        account.refresh_from_db()
        self.assertEqual(account.uid, "old")

    def test_empty_groups_valid(self):
        self.start()
        self.info["groups"] = []
        self.callback("confirm")

    def test_userinfo_subject_mismatch(self):
        self.start()
        self.info["sub"] = "other"
        self.callback()
        self.assertEqual(self.attempt().status, "failed")

    def test_reconnect_updates_only_original_account(self):
        account = SocialAccount.objects.create(
            user=self.user, provider="nextcloud", uid="nc-1"
        )
        self.start("reconnect")
        self.callback("reconnected")
        self.assertEqual(self.attempt().status, "completed")
        snapshot = ExternalAccountSnapshot.objects.get(account=account)
        self.assertCountEqual(
            snapshot.groups.values_list("gid", flat=True), self.info["groups"]
        )
        saved = json.loads(self.cipher.decrypt(bytes(snapshot.encrypted_data)))
        self.assertEqual(saved["sub"], account.uid)
        self.assertEqual(saved["refresh_token"], "refresh-only")

    def test_reconnect_wrong_subject(self):
        SocialAccount.objects.create(
            user=self.user, provider="nextcloud", uid="old"
        )
        self.start("reconnect")
        self.callback()
        self.assertFalse(ExternalAccountSnapshot.objects.exists())

    def test_signed_but_wrong_claims(self):
        for change in (
            {"iss": "https://other.example"},
            {"nonce": "wrong"},
            {"aud": "another-app"},
            {"azp": "other"},
            {"exp": 1},
            {"iat": int(time.time()) + 900},
            {"at_hash": "invalid"},
            {"sub": ""},
            {"aud": ["test-client", "third-party"]},
        ):
            with self.subTest(change=change):
                self.start()
                self.claims.update(change)
                self.tokens["id_token"] = self.sign()
                self.callback()
                self.assertEqual(self.http.call_count, 2)
                self.http.reset_mock()
                self.assertEqual(self.attempt().status, "failed")
                self.attempt().delete()

    def action(self, action, attempt=None, **extra):
        return self.post_json(
            f"/integrations/nextcloud/{action}",
            {"attempt_id": str(attempt or self.attempt().pk), **extra},
            secure=True,
            HTTP_HOST="joutak.ru",
            **self.headers,
        )

    def test_preview_confirm_and_allauth_listing(self):
        self.start()
        self.callback("confirm")
        preview = self.action("preview")
        self.assertEqual(preview.status_code, 200, preview.content)
        self.assertEqual(preview.json()["groups"], self.info["groups"])
        self.assertNotIn(b"access-only", preview.content)
        self.assertNotIn(b"refresh-only", preview.content)
        self.assertFalse(SocialAccount.objects.exists())
        self.assertEqual(self.action("confirm", sub="fake").status_code, 422)
        response = self.action("confirm")
        self.assertEqual(response.status_code, 200, response.content)
        account = SocialAccount.objects.get(user=self.user)
        self.assertEqual(account.uid, "nc-1")
        self.assertEqual(account.extra_data, {})
        self.assertCountEqual(
            account.integration_snapshot.groups.values_list("gid", flat=True),
            self.info["groups"],
        )
        self.assertFalse(SocialToken.objects.exists())
        saved = json.loads(
            self.cipher.decrypt(
                bytes(account.integration_snapshot.encrypted_data)
            )
        )
        self.assertEqual(saved["refresh_token"], "refresh-only")
        self.assertEqual(saved["account_id"], account.pk)
        self.assertEqual(self.attempt().status, "completed")
        self.assertIsNone(self.attempt().encrypted_result)
        self.assertEqual(self.action("confirm").status_code, 404)
        listing = self.client.get(
            self.headless("/account/providers"), **self.headers
        )
        self.assertEqual(listing.status_code, 200, listing.content)
        self.assertEqual(listing.json()["data"][0]["provider"]["flows"], [])

    def test_cancel_and_wrong_browser(self):
        self.start()
        self.callback("confirm")
        cookie = self.client.cookies.pop(browser_cookie_name(self.state))
        for action in ("preview", "confirm", "cancel"):
            self.assertEqual(self.action(action).status_code, 404)
        self.client.cookies[cookie.key] = cookie.value
        self.assertEqual(self.action("cancel").status_code, 200)
        self.assertIsNone(self.attempt().encrypted_result)
        self.assertEqual(self.attempt().status, "cancelled")
        self.assertFalse(SocialAccount.objects.exists())

    def test_replacement_and_rollback(self):
        old = SocialAccount.objects.create(
            user=self.user, provider="nextcloud", uid="old"
        )
        self.start("replace")
        self.callback("confirm")
        self.assertEqual(self.action("preview").json()["previous_sub"], "old")
        with (
            patch.object(
                ExternalAccountSnapshot.objects,
                "create",
                side_effect=RuntimeError("write failed"),
            ),
            self.assertRaises(RuntimeError),
        ):
            self.action("confirm")
        old.refresh_from_db()
        self.assertEqual(self.attempt().status, "awaiting_confirmation")
        self.assertEqual(self.action("confirm").status_code, 200)
        self.assertEqual(SocialAccount.objects.get().uid, "nc-1")

    def test_stale_replacement(self):
        old = SocialAccount.objects.create(
            user=self.user, provider="nextcloud", uid="old"
        )
        self.start("replace")
        self.callback("confirm")
        old.uid = "changed"
        old.save()
        self.assertEqual(self.action("confirm").status_code, 409)
        self.assertEqual(SocialAccount.objects.get().uid, "changed")

    def test_other_user_claimed_before_confirm(self):
        self.start()
        self.callback("confirm")
        other = get_user_model().objects.create_user(username="other")
        SocialAccount.objects.create(
            user=other, provider="nextcloud", uid="nc-1"
        )
        self.assertEqual(self.action("confirm").status_code, 409)
        self.assertEqual(SocialAccount.objects.get().user, other)
