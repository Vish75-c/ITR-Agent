"""Who is calling: what an authenticated public-API request carries as request.user."""

from dataclasses import dataclass


@dataclass(frozen=True)
class AuditActor:
    """Names the caller in audit logs of other features without being a Django user (so it is
    never written to a user foreign key; audit code reads only .username)."""

    username: str
    is_authenticated = False


@dataclass(frozen=True)
class ApiPrincipal:
    """A client company, authenticated by one of its keys."""

    client: object      # ApiClient
    key_id: int
    is_authenticated = True
    is_anonymous = False

    @property
    def username(self):
        return f"api:{self.client.slug}"

    @property
    def audit_actor(self):
        return AuditActor(self.username)
