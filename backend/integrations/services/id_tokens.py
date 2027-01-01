"""Validate Nextcloud ID tokens against the configured issuer's JWKS."""

import base64
import hashlib

import jwt
from allauth.socialaccount import app_settings
from django.conf import settings
from django.utils.crypto import constant_time_compare

from integrations.nextcloud import NEXTCLOUD_ISSUER, InvalidOIDCResponseError


def _signing_key(encoded: str, jwks: dict) -> jwt.PyJWK:
    # Unverified fields can only select a key from our trusted issuer.
    header = jwt.get_unverified_header(encoded)
    kid = header.get("kid")
    if header.get("alg") != "RS256" or "crit" in header:
        raise InvalidOIDCResponseError
    if "kid" in header and (not isinstance(kid, str) or not kid):
        raise InvalidOIDCResponseError
    keys = jwks.get("keys")
    if not isinstance(keys, list):
        raise InvalidOIDCResponseError
    candidates = [
        key
        for key in keys
        if isinstance(key, dict)
        and (kid is None or key.get("kid") == kid)
        and key.get("kty") == "RSA"
        and key.get("alg", "RS256") == "RS256"
        and key.get("use", "sig") == "sig"
        and isinstance(key.get("key_ops", []), list)
        and "verify" in key.get("key_ops", ["verify"])
        and isinstance(key.get("n"), str)
        and isinstance(key.get("e"), str)
        and "d" not in key
    ]
    if len(candidates) != 1:
        raise InvalidOIDCResponseError
    return jwt.PyJWK.from_dict(candidates[0], algorithm="RS256")


def verify_id_token(
    encoded: str, *, jwks: dict, nonce: str, access_token: str
) -> str:
    client_id = settings.NEXTCLOUD_CLIENT_ID
    claims = jwt.decode(
        encoded,
        key=_signing_key(encoded, jwks),
        algorithms=["RS256"],
        issuer=NEXTCLOUD_ISSUER,
        audience=client_id,
        options={"require": ["iss", "sub", "aud", "exp", "iat", "nonce"]},
    )
    # This client trusts no other audience.
    if (
        claims["aud"] not in (client_id, [client_id])
        or claims.get("azp", client_id) != client_id
        or not isinstance(claims["nonce"], str)
        or not constant_time_compare(claims["nonce"], nonce)
        or not claims["sub"].strip()
        or len(claims["sub"]) > app_settings.UID_MAX_LENGTH
    ):
        raise InvalidOIDCResponseError

    if "at_hash" in claims:
        # OIDC Core 3.1.3.6: left half of the hash for the signing algorithm.
        digest = hashlib.sha256(access_token.encode("ascii")).digest()
        expected = base64.urlsafe_b64encode(digest[:16]).rstrip(b"=")
        if not isinstance(claims["at_hash"], str) or not constant_time_compare(
            claims["at_hash"], expected
        ):
            raise InvalidOIDCResponseError
    return claims["sub"]
