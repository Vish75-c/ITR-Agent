"""Bearer API keys: Authorization: Bearer itr_live_<prefix>_<secret>."""

from rest_framework import status
from rest_framework.authentication import BaseAuthentication, get_authorization_header

from .errors import ApiAuthError, ApiError
from .keys import hash_key, looks_like_key
from .models import ApiKey
from .principal import ApiPrincipal


class ApiKeyAuthentication(BaseAuthentication):
    """Turns a Bearer key into an ApiPrincipal. No header = not authenticated (the permission
    then answers 401 missing_api_key); a bad, revoked or disabled key fails right here."""

    keyword = b"bearer"

    def authenticate(self, request):
        parts = get_authorization_header(request).split()
        if not parts or parts[0].lower() != self.keyword:
            return None
        if len(parts) != 2:
            raise _invalid()
        raw = parts[1].decode("latin-1")
        if not looks_like_key(raw):
            raise _invalid()
        key = ApiKey.objects.select_related("client").filter(key_hash=hash_key(raw)).first()
        if key is None:
            raise _invalid()
        if key.is_revoked:
            raise ApiAuthError("api_key_revoked", "This API key was revoked. Use another key.")
        if not key.client.is_active:
            raise ApiError("client_disabled", "This account is disabled. Contact support.",
                           status.HTTP_403_FORBIDDEN)
        key.touch()
        return ApiPrincipal(client=key.client, key_id=key.pk), key

    def authenticate_header(self, request):
        return 'Bearer realm="itr-api"'      # makes DRF answer 401 (not 403) without a key


def _invalid():
    return ApiAuthError("invalid_api_key", "The API key is not valid.")
