"""Exercise the installed Allauth redirect without enabling login in JouTak."""

from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from accounts.tests.base import APITestCase
from allauth.headless import app_settings
from allauth.socialaccount.internal import statekit
from allauth.socialaccount.models import SocialAccount
from allauth.socialaccount.providers import registry
from allauth.socialaccount.providers.openid_connect.provider import (
    OpenIDConnectProvider,
)
from backend.urls import urlpatterns as project_urls
from django.test import override_settings
from django.urls import include, path, resolve, reverse

from integrations.nextcloud import nextcloud_oidc_app

urlpatterns = [
    path(
        "accounts/",
        include("allauth.socialaccount.providers.openid_connect.urls"),
    ),
    *project_urls,
]

ISSUER = "https://cloud.joutak.ru"
CALLBACK = "/accounts/oidc/nextcloud/login/callback/"
APP = nextcloud_oidc_app(client_id="test-client", secret="test-only")


@override_settings(
    ROOT_URLCONF=__name__,
    SOCIALACCOUNT_ADAPTER="allauth.socialaccount.adapter.DefaultSocialAccountAdapter",
    ALLOWED_HOSTS=["joutak.ru", "testserver"],
    SOCIALACCOUNT_PROVIDERS={"openid_connect": {"APPS": [APP]}},
)
@patch.dict(registry.provider_map, openid_connect=OpenIDConnectProvider)
class NextcloudOIDCTests(APITestCase):
    def test_classic_provider_start_is_disabled_in_headless_mode(self):
        start = reverse(
            "openid_connect_login", kwargs={"provider_id": "nextcloud"}
        )
        response = self.client.post(f"{start}?process=connect")
        self.assertEqual(response.status_code, 404)

    def _start_connect(self, get):
        get.return_value.json.return_value = {
            "issuer": ISSUER,
            "authorization_endpoint": f"{ISSUER}/apps/oidc/authorize",
            "token_endpoint": f"{ISSUER}/apps/oidc/token",
        }
        token = self.signup_and_auth()["session_token"]
        response = self.client.post(
            self.headless("/auth/provider/redirect"),
            {
                "provider": "nextcloud",
                "process": "connect",
                "callback_url": "/account/security#linked",
            },
            **self.auth_headers(token),
            secure=True,
            HTTP_HOST="joutak.ru",
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            get.call_args.args[0], f"{ISSUER}/.well-known/openid-configuration"
        )
        self.assertNotIn(token, response.url)
        return token, urlsplit(response.url)

    @patch("requests.Session.get")
    def test_connect_redirect(self, get):
        _, url = self._start_connect(get)
        self.assertEqual(
            url._replace(query="").geturl(), f"{ISSUER}/apps/oidc/authorize"
        )
        query = parse_qs(url.query)
        self.assertEqual(query["client_id"], ["test-client"])
        self.assertEqual(query["response_type"], ["code"])
        self.assertEqual(
            query["redirect_uri"], [f"https://joutak.ru{CALLBACK}"]
        )
        self.assertEqual(resolve(CALLBACK).kwargs["provider_id"], "nextcloud")
        self.assertCountEqual(
            query["scope"][0].split(),
            ["openid", "profile", "groups", "offline_access"],
        )
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertIn("code_challenge", query)
        self.assertIn("state", query)
        self.assertNotIn("code_verifier", query)
        self.assertNotIn("client_secret", query)

    @patch("requests.Session.post")
    @patch("requests.Session.get")
    def test_browser_callback_cannot_read_app_session_state(self, get, post):
        token, url = self._start_connect(get)
        state = parse_qs(url.query)["state"][0]
        session = app_settings.TOKEN_STRATEGY.lookup_session(token)
        self.assertIn(state, session[statekit.STATES_SESSION_KEY])

        # A browser redirect has cookies, but no React X-Session-Token.
        response = self.client.get(
            CALLBACK,
            {"state": state, "code": "test-code"},
            secure=True,
            HTTP_HOST="joutak.ru",
        )
        self.assertTrue(response.wsgi_request.user.is_anonymous)
        self.assertNotIn(state, statekit.get_states(response.wsgi_request))
        self.assertEqual(response.status_code, 302)
        self.assertIn("error", parse_qs(urlsplit(response.url).query))
        self.assertEqual(urlsplit(response.url).path, "/account/security")
        self.assertEqual(urlsplit(response.url).fragment, "linked")
        post.assert_not_called()
        self.assertFalse(SocialAccount.objects.exists())
