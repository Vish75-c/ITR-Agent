"""The base every public API endpoint is built on. Subclass ApiView and you get: Bearer-key
authentication, client-only access, the per-client rate limit, JSON in and out, and the
{"code", "message"} error format. request.user is an ApiPrincipal."""

from rest_framework.parsers import JSONParser
from rest_framework.renderers import JSONRenderer
from rest_framework.views import APIView

from .authentication import ApiKeyAuthentication
from .errors import api_exception_handler
from .permissions import IsApiClient
from .throttling import ApiKeyRateThrottle


class ApiView(APIView):
    authentication_classes = [ApiKeyAuthentication]
    permission_classes = [IsApiClient]
    throttle_classes = [ApiKeyRateThrottle]
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]

    def get_exception_handler(self):
        return api_exception_handler

    @property
    def principal(self):
        return self.request.user
