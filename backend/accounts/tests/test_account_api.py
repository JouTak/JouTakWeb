from __future__ import annotations

from io import BytesIO
from unittest.mock import Mock, patch

from accounts.services.profile import ProfileService
from accounts.tests.base import APITestCase
from allauth.account.models import EmailAddress
from allauth.usersessions.models import UserSession
from core.models import UserProfile, UserSessionMeta
from django.contrib.auth import (
    BACKEND_SESSION_KEY,
    HASH_SESSION_KEY,
    SESSION_KEY,
    get_user_model,
)
from django.contrib.sessions.backends.db import SessionStore
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone
from featureflags.models import FeatureGroup
from ninja.errors import HttpError
from PIL import Image

User = get_user_model()


class AccountApiTests(APITestCase):
    def create_authenticated_user(self) -> tuple[User, str]:
        payload = self.signup_and_auth()
        user = User.objects.get(email=payload["email"].lower())
        return user, payload["session_token"]

    def test_design_preference_requires_membership_and_allows_reset(self):

        user, token = self.create_authenticated_user()
        headers = self.auth_headers(token)
        path = "/account/design"

        def read():
            return self.client.get(self.api("/auth/me"), **headers).json()[
                "prefer_legacy_design"
            ]

        def update(value):
            return self.patch_json(
                path, {"prefer_legacy_design": value}, **headers
            )

        self.assertIsNone(read())
        self.assertEqual(update(True).status_code, 403)
        self.assertEqual(update("false").status_code, 422)
        group = FeatureGroup.objects.get(slug="website-design-testers")
        group.members.add(user)
        self.assertIs(read(), False)
        self.assertEqual(update(True).status_code, 200)
        self.assertIs(read(), True)
        group.members.remove(user)
        self.assertIs(read(), True)
        self.assertEqual(update(False).status_code, 200)
        self.assertIsNone(read())

    def _ensure_current_session_key(self) -> str:
        session = self.client.session
        if not session.session_key:
            session["test"] = "1"
            session.save()
        return session.session_key

    def _prepare_sessions(self, user: User) -> tuple[str, str]:
        current_key = self._ensure_current_session_key()
        UserSession.objects.get_or_create(
            user=user,
            session_key=current_key,
            defaults={"ip": "127.0.0.1", "user_agent": "current"},
        )

        other_store = SessionStore()
        other_store[SESSION_KEY] = str(user.pk)
        other_store[BACKEND_SESSION_KEY] = (
            "django.contrib.auth.backends.ModelBackend"
        )
        other_store[HASH_SESSION_KEY] = user.get_session_auth_hash()
        other_store.save()
        other_key = other_store.session_key
        UserSession.objects.create(
            user=user,
            session_key=other_key,
            ip="127.0.0.2",
            user_agent="other",
        )
        return current_key, other_key

    def _revoke_token(self, user: User, token: str) -> None:
        UserSessionMeta.objects.update_or_create(
            user=user,
            session_key=token,
            defaults={
                "session_token": token,
                "revoked_reason": "manual",
                "revoked_at": timezone.now(),
            },
        )

    def test_profile_patch_success_completes_personalization(self) -> None:
        user, token = self.create_authenticated_user()

        response = self.patch_json(
            "/account/profile",
            {
                "first_name": "Ivan",
                "last_name": "Ivanov",
                "vk_username": "https://vk.com/id12345",
                "minecraft_nick": "MineCraft_1",
                "minecraft_has_license": True,
                "is_itmo_student": True,
                "itmo_isu": "1234567",
            },
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data["ok"], True)
        self.assertEqual(data["profile_state"], "personalized")
        self.assertEqual(data["personalization_context"], "complete")
        self.assertEqual(data["personalization_prompt_variant"], "none")
        self.assertEqual(data["missing_fields"], [])

        profile = UserProfile.objects.get(user=user)
        self.assertEqual(profile.vk_username, "id12345")
        self.assertEqual(profile.minecraft_nick, "MineCraft_1")
        self.assertEqual(profile.minecraft_has_license, True)
        self.assertEqual(profile.is_itmo_student, True)
        self.assertEqual(profile.itmo_isu, "1234567")
        self.assertIsNotNone(profile.completed_at)

    def test_profile_patch_invalid_minecraft_nick_returns_field_error(
        self,
    ) -> None:
        _, token = self.create_authenticated_user()
        response = self.patch_json(
            "/account/profile",
            {
                "vk_username": "valid_vk",
                "minecraft_nick": "x",
                "minecraft_has_license": True,
                "is_itmo_student": False,
            },
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 422, response.content)

    def test_profile_patch_clears_itmo_isu_for_non_itmo(self) -> None:
        user, token = self.create_authenticated_user()
        first = self.patch_json(
            "/account/profile",
            {
                "vk_username": "test_vk",
                "minecraft_nick": "Player123",
                "minecraft_has_license": True,
                "is_itmo_student": True,
                "itmo_isu": "7654321",
            },
            **self.auth_headers(token),
        )
        self.assertEqual(first.status_code, 200, first.content)

        second = self.patch_json(
            "/account/profile",
            {"is_itmo_student": False, "itmo_isu": "9999999"},
            **self.auth_headers(token),
        )
        self.assertEqual(second.status_code, 200, second.content)
        profile = UserProfile.objects.get(user=user)
        self.assertEqual(profile.is_itmo_student, False)
        self.assertIsNone(profile.itmo_isu)

    def test_profile_patch_rejects_overlong_first_name(self) -> None:
        _, token = self.create_authenticated_user()
        max_length = User._meta.get_field("first_name").max_length or 1
        response = self.patch_json(
            "/account/profile",
            {"first_name": "x" * (max_length + 1)},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 422, response.content)

    def test_profile_patch_rejects_invalid_vk_at_schema_boundary(
        self,
    ) -> None:
        _, token = self.create_authenticated_user()
        response = self.patch_json(
            "/account/profile",
            {"vk_username": "bad username with spaces"},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 422, response.content)

    def test_profile_patch_rejects_invalid_itmo_isu_at_schema_boundary(
        self,
    ) -> None:
        _, token = self.create_authenticated_user()
        response = self.patch_json(
            "/account/profile",
            {"is_itmo_student": True, "itmo_isu": "abc"},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 422, response.content)

    def test_account_delete_requires_correct_password(self) -> None:
        user, token = self.create_authenticated_user()
        response = self.post_json(
            "/account/delete",
            {"current_password": "WrongPass123!"},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.assertTrue(User.objects.filter(pk=user.pk).exists())

    def test_account_delete_success_removes_user(self) -> None:
        user, token = self.create_authenticated_user()
        response = self.post_json(
            "/account/delete",
            {"current_password": self.default_password},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(User.objects.filter(pk=user.pk).exists())

    def test_account_delete_requires_current_password_field(self) -> None:
        _, token = self.create_authenticated_user()
        response = self.post_json(
            "/account/delete",
            {},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 422, response.content)

    def test_account_delete_success_invalidates_current_session(self) -> None:
        _, token = self.create_authenticated_user()
        me_before = self.client.get(
            self.api("/auth/me"),
            **self.auth_headers(token),
        )
        self.assertEqual(me_before.status_code, 200, me_before.content)

        response = self.post_json(
            "/account/delete",
            {"current_password": self.default_password},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 200, response.content)

        me_after = self.client.get(
            self.api("/auth/me"),
            **self.auth_headers(token),
        )
        self.assertEqual(me_after.status_code, 401, me_after.content)

    def test_protected_post_endpoints_require_authentication(self) -> None:
        cases = (
            ("/account/delete", {"current_password": self.default_password}),
            (
                "/account/sessions/bulk",
                {"all_except_current": True, "reason": "manual"},
            ),
            (
                "/account/sessions/_bulk",
                {"all_except_current": True, "reason": "manual"},
            ),
        )
        for path, payload in cases:
            with self.subTest(path=path):
                response = self.post_json(path, payload)
                self.assertEqual(response.status_code, 401, response.content)

    def test_bulk_revoke_rejects_unbounded_ids_at_schema_boundary(
        self,
    ) -> None:
        _, token = self.create_authenticated_user()
        response = self.post_json(
            "/account/sessions/bulk",
            {"ids": [f"session-{index}" for index in range(101)]},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 422, response.content)

    def test_bulk_revoke_rejects_invalid_reason_at_schema_boundary(
        self,
    ) -> None:
        _, token = self.create_authenticated_user()
        response = self.post_json(
            "/account/sessions/bulk",
            {"all_except_current": True, "reason": "bad reason"},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 422, response.content)

    def test_profile_patch_requires_authentication(self) -> None:
        response = self.patch_json(
            "/account/profile",
            {"vk_username": "id12345"},
        )
        self.assertEqual(response.status_code, 401, response.content)

    def test_avatar_upload_returns_ok_for_user_without_avatar_field(
        self,
    ) -> None:
        _, token = self.create_authenticated_user()
        avatar = SimpleUploadedFile(
            "avatar.png", b"fake-image", content_type="image/png"
        )
        response = self.client.post(
            self.api("/account/avatar"),
            data={"avatar": avatar},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["ok"], True)

    def test_avatar_upload_requires_authentication(self) -> None:
        avatar = SimpleUploadedFile(
            "avatar.png", b"fake-image", content_type="image/png"
        )
        response = self.client.post(
            self.api("/account/avatar"),
            data={"avatar": avatar},
        )
        self.assertEqual(response.status_code, 401, response.content)

    def test_avatar_upload_requires_file_field(self) -> None:
        _, token = self.create_authenticated_user()
        response = self.client.post(
            self.api("/account/avatar"),
            data={},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 422, response.content)

    def test_avatar_validation_rejects_large_dimensions(self) -> None:
        image = BytesIO()
        Image.new("RGB", (20, 20), color="red").save(image, format="PNG")
        avatar = SimpleUploadedFile(
            "avatar.png", image.getvalue(), content_type="image/png"
        )

        with override_settings(AVATAR_MAX_PIXELS=100):
            with self.assertRaisesMessage(
                HttpError, "avatar image dimensions are too large"
            ):
                ProfileService._validate_avatar_upload(avatar)

    def test_avatar_normalization_reencodes_valid_image(self) -> None:
        image = BytesIO()
        Image.new("RGB", (4, 4), color="red").save(image, format="PNG")
        avatar = SimpleUploadedFile(
            "avatar.png", image.getvalue(), content_type="image/png"
        )

        extension, normalized = ProfileService._normalize_avatar_file(avatar)

        self.assertEqual(extension, "png")
        with Image.open(BytesIO(normalized.read())) as normalized_image:
            self.assertEqual(normalized_image.format, "PNG")
            self.assertEqual(normalized_image.size, (4, 4))

    def test_avatar_normalization_rejects_oversized_output(self) -> None:
        image = BytesIO()
        Image.new("RGB", (64, 64), color="red").save(
            image, format="JPEG", quality=1, optimize=True
        )
        raw_image = image.getvalue()
        avatar = SimpleUploadedFile(
            "avatar.jpg", raw_image, content_type="image/jpeg"
        )
        _, normalized = ProfileService._normalize_avatar_file(avatar)
        normalized_size = len(normalized.read())
        self.assertGreater(normalized_size, len(raw_image))

        limited_avatar = SimpleUploadedFile(
            "avatar.jpg", raw_image, content_type="image/jpeg"
        )
        with override_settings(AVATAR_MAX_UPLOAD_BYTES=normalized_size - 1):
            with self.assertRaisesMessage(
                HttpError, "avatar file is too large"
            ):
                ProfileService._normalize_avatar_file(limited_avatar)

    def test_email_change_requires_email_field(self) -> None:
        _, token = self.create_authenticated_user()
        response = self.headless_post_json(
            "/account/email",
            {},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.assertTrue(response.json().get("errors"))

    def test_email_status_requires_authentication(self) -> None:
        response = self.client.get(self.headless("/account/email"))
        self.assertEqual(response.status_code, 401, response.content)

    def test_email_status_returns_email_addresses(self) -> None:
        user, token = self.create_authenticated_user()
        response = self.client.get(
            self.headless("/account/email"),
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()["data"]
        self.assertTrue(
            any(item["email"] == user.email for item in data),
            response.content,
        )

    def test_email_status_rejects_revoked_session(self) -> None:
        user, token = self.create_authenticated_user()
        self._revoke_token(user, token)
        self.client.cookies.clear()
        response = self.client.get(
            self.headless("/account/email"),
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 410, response.content)

    def test_email_change_invalid_email_returns_400(self) -> None:
        _, token = self.create_authenticated_user()
        response = self.headless_post_json(
            "/account/email",
            {"email": "bad-email"},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.assertTrue(response.json().get("errors"))

    @patch("allauth.account.models.EmailAddress.send_confirmation")
    def test_email_change_rejects_verified_email_of_other_user(
        self,
        send_confirmation_mock: Mock,
    ) -> None:
        _, token = self.create_authenticated_user()
        send_confirmation_mock.reset_mock()
        taken_email = self.unique_email("taken")
        other_user = User.objects.create_user(
            username=self.unique_username("other"),
            email=taken_email,
            password=self.default_password,
        )
        EmailAddress.objects.update_or_create(
            user=other_user,
            email=taken_email,
            defaults={"primary": True, "verified": True},
        )

        response = self.headless_post_json(
            "/account/email",
            {"email": taken_email.upper()},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["data"])
        send_confirmation_mock.assert_called_once()

    @patch("allauth.account.models.EmailAddress.send_confirmation")
    def test_email_change_normalizes_and_keeps_pending_email(
        self,
        send_confirmation_mock: Mock,
    ) -> None:
        user, token = self.create_authenticated_user()
        send_confirmation_mock.reset_mock()
        EmailAddress.objects.create(
            user=user,
            email="stale_pending@example.com",
            verified=False,
            primary=False,
        )
        new_email = "  MiXeD.Case+tag@Example.COM  "
        response = self.headless_post_json(
            "/account/email",
            {"email": new_email},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 200, response.content)
        pending = EmailAddress.objects.filter(
            user=user, verified=False, primary=False
        )
        self.assertEqual(pending.count(), 1)
        self.assertEqual(pending.first().email, "mixed.case+tag@example.com")
        send_confirmation_mock.assert_called_once()

    @patch("allauth.account.models.EmailAddress.send_confirmation")
    def test_email_change_same_email_is_idempotent(
        self,
        send_confirmation_mock: Mock,
    ) -> None:
        user, token = self.create_authenticated_user()
        send_confirmation_mock.reset_mock()
        response = self.headless_post_json(
            "/account/email",
            {"email": user.email},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 400, response.content)
        send_confirmation_mock.assert_not_called()

    @patch("allauth.account.models.EmailAddress.send_confirmation")
    def test_email_change_new_email_sends_confirmation(
        self,
        send_confirmation_mock: Mock,
    ) -> None:
        user, token = self.create_authenticated_user()
        send_confirmation_mock.reset_mock()
        new_email = self.unique_email("change")
        response = self.headless_post_json(
            "/account/email",
            {"email": new_email},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 200, response.content)
        send_confirmation_mock.assert_called_once()
        self.assertTrue(
            EmailAddress.objects.filter(user=user, email=new_email).exists()
        )

    @patch("allauth.account.models.EmailAddress.send_confirmation")
    def test_email_resend_sends_for_unverified_email(
        self,
        send_confirmation_mock: Mock,
    ) -> None:
        user, token = self.create_authenticated_user()
        send_confirmation_mock.reset_mock()
        EmailAddress.objects.update_or_create(
            user=user,
            email=user.email,
            defaults={"primary": True, "verified": False},
        )

        response = self.headless_put_json(
            "/account/email",
            {"email": user.email},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 200, response.content)
        send_confirmation_mock.assert_called_once()

    @patch("allauth.account.models.EmailAddress.send_confirmation")
    def test_email_resend_noop_when_all_emails_verified(
        self,
        send_confirmation_mock: Mock,
    ) -> None:
        user, token = self.create_authenticated_user()
        send_confirmation_mock.reset_mock()
        EmailAddress.objects.update_or_create(
            user=user,
            email=user.email,
            defaults={"primary": True, "verified": True},
        )
        EmailAddress.objects.filter(user=user, verified=False).delete()

        response = self.headless_put_json(
            "/account/email",
            {"email": user.email},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 200, response.content)
        send_confirmation_mock.assert_called_once()

    def test_sessions_bulk_post_revokes_all_except_current(self) -> None:
        user, token = self.create_authenticated_user()
        _, other_key = self._prepare_sessions(user)

        response = self.post_json(
            "/account/sessions/bulk",
            {"all_except_current": True, "reason": "manual"},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data["ok"], True)
        self.assertIn(other_key, data["revoked_ids"])

        store = SessionStore(session_key=other_key)
        self.assertFalse(store.exists(other_key))

    def test_sessions_list_requires_authentication(self) -> None:
        response = self.client.get(self.api("/account/sessions"))
        self.assertEqual(response.status_code, 401, response.content)

    def test_sessions_list_returns_current_and_other_sessions(self) -> None:
        user, token = self.create_authenticated_user()
        current_key, other_key = self._prepare_sessions(user)
        response = self.client.get(
            self.api("/account/sessions"),
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 200, response.content)
        sessions = response.json()["sessions"]
        ids = {row["id"] for row in sessions}
        self.assertIn(current_key, ids)
        self.assertIn(other_key, ids)
        current_row = next(
            (row for row in sessions if row["id"] == current_key),
            None,
        )
        self.assertIsNotNone(current_row)
        self.assertEqual(current_row["current"], True)

    def test_sessions_bulk_without_scope_returns_400(self) -> None:
        _, token = self.create_authenticated_user()
        response = self.post_json(
            "/account/sessions/bulk",
            {},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 400, response.content)

    def test_sessions_bulk_skips_already_revoked_session_without_crashing(
        self,
    ) -> None:
        user, token = self.create_authenticated_user()
        _, other_key = self._prepare_sessions(user)
        UserSessionMeta.objects.update_or_create(
            user=user,
            session_key=other_key,
            defaults={
                "revoked_reason": "manual",
                "revoked_at": timezone.now(),
            },
        )

        response = self.post_json(
            "/account/sessions/bulk",
            {"all_except_current": True, "reason": "manual"},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn(other_key, response.json()["revoked_ids"])

    def test_sessions_bulk_rejects_conflicting_scope(self) -> None:
        user, token = self.create_authenticated_user()
        _, other_key = self._prepare_sessions(user)
        response = self.post_json(
            "/account/sessions/bulk",
            {"ids": [other_key], "all_except_current": True},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 400, response.content)

    def test_sessions_bulk_compat_endpoint_revokes_all_except_current(
        self,
    ) -> None:
        user, token = self.create_authenticated_user()
        _, other_key = self._prepare_sessions(user)

        response = self.post_json(
            "/account/sessions/_bulk",
            {"all_except_current": True, "reason": "manual"},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn(other_key, response.json()["revoked_ids"])

    def test_sessions_bulk_compat_without_scope_returns_400(self) -> None:
        _, token = self.create_authenticated_user()
        response = self.post_json(
            "/account/sessions/_bulk",
            {},
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 400, response.content)

    def test_revoke_single_session_requires_authentication(self) -> None:
        response = self.client.delete(
            self.api("/account/sessions/nonexistent")
        )
        self.assertEqual(response.status_code, 401, response.content)

    def test_revoke_single_session_returns_404_for_unknown_sid(self) -> None:
        _, token = self.create_authenticated_user()
        response = self.client.delete(
            self.api("/account/sessions/not_found"),
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 404, response.content)

    def test_revoke_single_session_rejects_invalid_reason(self) -> None:
        user, token = self.create_authenticated_user()
        _, other_key = self._prepare_sessions(user)
        response = self.client.delete(
            self.api(f"/account/sessions/{other_key}?reason=bad%20reason"),
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertIn("reason", response.json().get("fields") or {})

    def test_revoke_single_session_success(self) -> None:
        user, token = self.create_authenticated_user()
        _, other_key = self._prepare_sessions(user)

        response = self.client.delete(
            self.api(f"/account/sessions/{other_key}?reason=manual:single"),
            **self.auth_headers(token),
        )
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data["ok"], True)
        self.assertEqual(data["id"], other_key)
        self.assertEqual(data["revoked_reason"], "manual:single")

        store = SessionStore(session_key=other_key)
        self.assertFalse(store.exists(other_key))

        list_response = self.client.get(
            self.api("/account/sessions"),
            **self.auth_headers(token),
        )
        self.assertEqual(list_response.status_code, 200, list_response.content)
        rows = list_response.json()["sessions"]
        revoked = next((row for row in rows if row["id"] == other_key), None)
        self.assertIsNotNone(revoked)
        self.assertEqual(revoked["revoked"], True)
