"""Public API errors: every failure answers {"code": ..., "message": ...} (plus "fields" for
invalid input), with a stable machine-readable code. Used only by views built on
api_access.http.ApiView; the staff API keeps DRF's default format."""

import logging

from rest_framework import exceptions as drf
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

log = logging.getLogger("api_access")


class ApiError(drf.APIException):
    """A failure with a public code. retry_after (seconds) becomes a Retry-After header."""

    def __init__(self, code, message, http_status=status.HTTP_400_BAD_REQUEST, retry_after=None):
        super().__init__(detail=message, code=code)
        self.code, self.message, self.status_code, self.retry_after = code, message, http_status, retry_after


class ApiAuthError(ApiError, drf.AuthenticationFailed):
    """A key that cannot be used (401). Being an AuthenticationFailed makes DRF add the
    WWW-Authenticate header the HTTP spec requires on a 401."""

    def __init__(self, code, message):
        super().__init__(code, message, status.HTTP_401_UNAUTHORIZED)


# DRF's own exceptions -> (public code, message). The message is DRF's unless given here.
_DRF_CODES = [
    (drf.Throttled, "rate_limited", "Too many requests. Slow down and retry after the Retry-After seconds."),
    (drf.NotAuthenticated, "missing_api_key", "Send your API key as 'Authorization: Bearer <key>'."),
    (drf.ValidationError, "invalid_request", "The request body is not valid. See 'fields'."),
    (drf.ParseError, "invalid_json", "The request body is not valid JSON."),
    (drf.UnsupportedMediaType, "unsupported_media_type", "Send the body as application/json."),
    (drf.MethodNotAllowed, "method_not_allowed", None),
    (drf.NotFound, "not_found", "Not found."),
]


def _code_and_message(exc):
    if isinstance(exc, ApiError):
        return exc.code, exc.message
    for cls, code, message in _DRF_CODES:
        if isinstance(exc, cls):
            return code, message or str(exc.detail)
    codes = exc.get_codes() if hasattr(exc, "get_codes") else None
    code = codes if isinstance(codes, str) else "error"
    return code, str(getattr(exc, "detail", exc))


def api_exception_handler(exc, context):
    response = drf_exception_handler(exc, context)
    if response is None:                         # not an API exception: a bug. Never leak details.
        log.exception("Unhandled error in %s", context.get("view").__class__.__name__, exc_info=exc)
        return Response({"code": "internal_error", "message": "Something went wrong on our side."},
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    code, message = _code_and_message(exc)
    body = {"code": code, "message": message}
    if isinstance(exc, drf.ValidationError):
        body["fields"] = response.data
    response.data = body
    if getattr(exc, "retry_after", None):
        response["Retry-After"] = str(int(exc.retry_after))
    return response
