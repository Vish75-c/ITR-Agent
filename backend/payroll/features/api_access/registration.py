"""Use cases for managing client companies: register one, issue / revoke keys, rotate the
webhook secret. Used by the management commands and the admin. Secrets are returned once to
the caller and never stored in clear."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify

from .keys import NewKey, generate_key, generate_webhook_secret
from .models import ApiClient, ApiKey


class RegistrationError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


@dataclass(frozen=True)
class Registered:
    client: ApiClient
    webhook_secret: str      # shown once

    def __repr__(self):
        return f"Registered(client={self.client!r}, webhook_secret='***')"


def validate_webhook_url(url):
    """https only (http allowed only when PUBLIC_API['ALLOW_HTTP_WEBHOOKS'], e.g. local dev)."""
    url = (url or "").strip()
    if not url:
        return ""
    parts = urlsplit(url)
    allowed = ("https", "http") if settings.PUBLIC_API.get("ALLOW_HTTP_WEBHOOKS") else ("https",)
    if parts.scheme not in allowed or not parts.hostname:
        raise RegistrationError("bad_webhook_url", f"The webhook URL must start with {' or '.join(allowed)}://")
    return url


def register_client(*, name, slug=None, webhook_url="", rate_limit_per_minute=None, daily_quota=None):
    slug = slugify(slug or name)[:50]
    if not slug:
        raise RegistrationError("bad_slug", "Give the client a name or slug with letters or digits.")
    if ApiClient.objects.filter(slug=slug).exists():
        raise RegistrationError("duplicate_slug", f"A client with slug {slug!r} already exists.")
    secret = generate_webhook_secret()
    client = ApiClient(name=name.strip(), slug=slug, webhook_url=validate_webhook_url(webhook_url))
    if rate_limit_per_minute is not None:
        client.rate_limit_per_minute = rate_limit_per_minute
    if daily_quota is not None:
        client.daily_quota = daily_quota
    client.set_webhook_secret(secret)
    client.save()
    return Registered(client=client, webhook_secret=secret)


def issue_key(client, name=""):
    """A new key for `client`. Returns (ApiKey, NewKey); NewKey.raw is the only copy."""
    new: NewKey = generate_key()
    key = ApiKey.objects.create(client=client, name=name, prefix=new.prefix, key_hash=new.key_hash)
    return key, new


def revoke_key(prefix):
    """Revoke the key with this prefix. Takes effect on the next request. Idempotent."""
    with transaction.atomic():
        key = ApiKey.objects.select_for_update().filter(prefix=prefix).first()
        if key is None:
            raise RegistrationError("unknown_key", f"No key with prefix {prefix!r}.")
        if key.revoked_at is None:
            key.revoked_at = timezone.now()
            key.save(update_fields=["revoked_at"])
    return key


def rotate_webhook_secret(client):
    secret = generate_webhook_secret()
    client.set_webhook_secret(secret)
    client.save(update_fields=["webhook_secret_encrypted", "updated_at"])
    return secret
