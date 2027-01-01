"""Shared Nextcloud client and validated UserInfo fields."""


class InvalidOIDCResponseError(ValueError):
    """Never include provider responses or secrets in the exception."""


NEXTCLOUD_ISSUER = "https://cloud.joutak.ru"


def nextcloud_oidc_app(*, client_id: str, secret: str) -> dict:
    return {
        "provider_id": "nextcloud",
        "name": "JouTak Cloud",
        "client_id": client_id,
        "secret": secret,
        "settings": {
            "server_url": NEXTCLOUD_ISSUER,
            "scope": ["openid", "profile", "groups", "offline_access"],
            "oauth_pkce_enabled": True,
            "token_auth_method": "client_secret_basic",
            "fetch_userinfo": True,
        },
    }


def verified_profile(info: dict, sub: str) -> dict:
    groups = info.get("groups")
    if (
        info.get("sub") != sub
        or not isinstance(groups, list)
        or not all(
            isinstance(gid, str)
            and gid.strip()
            and len(gid) <= 255
            and "\0" not in gid
            for gid in groups
        )
    ):
        raise InvalidOIDCResponseError
    return {
        "sub": sub,
        "groups": groups,
        **{
            key: info[key]
            for key in ("preferred_username", "name", "picture")
            if isinstance(info.get(key), str)
        },
    }
