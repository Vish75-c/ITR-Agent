from rest_framework.permissions import BasePermission

from .principal import ApiPrincipal


class IsApiClient(BasePermission):
    """Only requests authenticated by an API key (a staff session is not enough)."""

    def has_permission(self, request, view):
        return isinstance(request.user, ApiPrincipal)
