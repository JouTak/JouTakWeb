from urllib.parse import urlencode

from django.conf import settings
from django.db import transaction
from django.http import HttpRequest, HttpResponseRedirect
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from ninja.errors import HttpError

from integrations.services.callback import process_callback
from integrations.services.link_attempts import (
    InvalidLinkAttemptError,
    Operation,
)


@transaction.non_atomic_requests
@never_cache
@require_GET
def nextcloud_callback(request: HttpRequest) -> HttpResponseRedirect:
    try:
        attempt = process_callback(request)
    except InvalidLinkAttemptError, HttpError:
        query = {"link": "error"}
    else:
        if attempt.operation == Operation.RECONNECT:
            query = {"link": "reconnected"}
        else:
            query = {"link": "confirm", "attempt": str(attempt.pk)}
    base = settings.FRONTEND_BASE_URL.rstrip("/")
    response = HttpResponseRedirect(
        f"{base}/account/security?{urlencode(query)}#linked"
    )
    response["Referrer-Policy"] = "no-referrer"
    return response
