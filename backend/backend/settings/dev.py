from pathlib import Path

import dj_database_url
from decouple import Csv, config
from observability.logging import build_logging_config

from . import base as base_settings

globals().update(base_settings.as_public_settings())

DEBUG = True
if not base_settings.SECRET_KEY:
    SECRET_KEY = "dev-only-insecure-secret-key-change-me"

ALLOWED_HOSTS = config(
    "DJANGO_ALLOWED_HOSTS",
    default=(
        "127.0.0.1,localhost,joutak.localhost,api.localhost,admin.localhost"
    ),
    cast=Csv(),
)
CSRF_TRUSTED_ORIGINS = config(
    "DJANGO_CSRF_TRUSTED_ORIGINS",
    default=(
        "http://localhost,http://localhost:5173,"
        "http://127.0.0.1,http://127.0.0.1:5173,"
        "http://joutak.localhost,http://api.localhost,"
        "http://api.localhost:8000,http://admin.localhost,"
        "http://admin.localhost:8000"
    ),
    cast=Csv(),
)
CORS_ALLOW_ALL_ORIGINS = config(
    "CORS_ALLOW_ALL_ORIGINS",
    cast=bool,
    default=True,
)

# Compose supplies DATABASE_URL for its PostgreSQL service. Keeping the
# SQLite fallback makes a native backend checkout zero-configuration.
DATABASE_URL = config("DATABASE_URL", default="").strip()
if DATABASE_URL:
    DATABASES = {
        "default": dj_database_url.parse(
            DATABASE_URL,
            conn_max_age=config("DB_CONN_MAX_AGE", cast=int, default=0),
            ssl_require=config("DB_SSL_REQUIRED", cast=bool, default=False),
        )
    }
    DATABASES["default"]["ATOMIC_REQUESTS"] = True
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": base_settings.BASE_DIR / "db.sqlite3",
        }
    }

EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# In dev, keep the production aliases but use isolated in-memory stores (no
# cache tables are needed with SQLite).
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "joutak-dev-default",
        "OPTIONS": {"MAX_ENTRIES": 100000},
    },
    "ratelimit": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "joutak-dev-ratelimit",
        "OPTIONS": {"MAX_ENTRIES": 100000},
    },
    "webauthn_replay": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "joutak-dev-webauthn-replay",
        "OPTIONS": {"MAX_ENTRIES": 100000},
    },
}

SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
# base.py is imported before DEBUG is overridden above, so cookie defaults
# derived from base_settings.DEBUG would otherwise stay production-secure.
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
JWT_REFRESH_COOKIE_SECURE = False
SECURE_SSL_REDIRECT = False
SECURE_HSTS_SECONDS = 0

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
}

# Compose keeps uploaded files outside the read-only source bind. Native
# development retains Django's usual backend/media location.
MEDIA_ROOT = Path(config("MEDIA_ROOT", default=str(base_settings.MEDIA_ROOT)))

HEADLESS_SERVE_SPECIFICATION = True
MFA_WEBAUTHN_ALLOW_INSECURE_ORIGIN = config(
    "MFA_WEBAUTHN_ALLOW_INSECURE_ORIGIN",
    cast=bool,
    default=True,
)

# Local WebAuthn is intentionally explicit and isolated from production.
WEBAUTHN_RP_ID = base_settings.WEBAUTHN_RP_ID
WEBAUTHN_RP_NAME = base_settings.WEBAUTHN_RP_NAME
WEBAUTHN_ACCOUNT_ORIGINS = base_settings.WEBAUTHN_ACCOUNT_ORIGINS
WEBAUTHN_ADMIN_ORIGINS = base_settings.WEBAUTHN_ADMIN_ORIGINS
WEBAUTHN_ALLOWED_ORIGINS = base_settings.WEBAUTHN_ALLOWED_ORIGINS

LOGGING = build_logging_config(root_level="DEBUG")

# Only the loopback-only dev launcher enables trust in the Vite proxy.
if config("JOUTAK_LOCAL_HTTPS", default=False, cast=bool):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    JWT_REFRESH_COOKIE_SECURE = True
    # Django's development server logs the full callback query by default.
    LOGGING["loggers"] = {
        "django.server": {"handlers": [], "propagate": False},
    }

    # Only this alternate cluster uses Redis. The default queue stays on ORM.
    _socket = config("JOUTAK_Q_REDIS_SOCKET", default="")
    if _socket:
        Q_CLUSTER = {
            **base_settings.Q_CLUSTER,
            "ALT_CLUSTERS": {
                **base_settings.Q_CLUSTER["ALT_CLUSTERS"],
                "integrations": {
                    **base_settings.Q_CLUSTER["ALT_CLUSTERS"]["integrations"],
                    "orm": None,
                    "redis": {"unix_socket_path": _socket},
                },
            },
        }
