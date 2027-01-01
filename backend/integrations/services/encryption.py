from accounts.api.errors import raise_structured_error
from cryptography.fernet import Fernet
from django.conf import settings


def integration_cipher() -> Fernet:
    try:
        return Fernet(settings.INTEGRATIONS_ENCRYPTION_KEY)
    except ValueError, TypeError:
        raise_structured_error(
            503,
            detail="Integration unavailable",
            error_code="integration_unavailable",
        )
