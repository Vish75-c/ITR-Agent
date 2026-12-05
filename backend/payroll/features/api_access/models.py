"""ApiClient: a client company. ApiKey: one of its secret keys (only the hash is stored)."""

from datetime import timedelta

from django.db import connection, models
from django.db.models import Q
from django.utils import timezone

from payroll.features.tax_fetch import crypto     # Fernet with TAX_FETCH_FERNET_KEY


class ApiClientManager(models.Manager):
    def lock(self, pk):
        """The client row, locked until the surrounding transaction ends. Every check that
        must hold across concurrent requests of one client (the daily quota, idempotency
        keys) runs under this lock. Lock order everywhere: api_client, then tax_customer."""
        if not connection.in_atomic_block:
            raise RuntimeError("ApiClient.objects.lock() must run inside transaction.atomic().")
        return self.select_for_update().get(pk=pk)


class ApiClient(models.Model):
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=50, unique=True, help_text="short id, e.g. quickloan")
    is_active = models.BooleanField(default=True, help_text="off = every key of this client is refused")
    rate_limit_per_minute = models.PositiveIntegerField(default=120, help_text="requests per minute; 0 = no limit")
    daily_quota = models.PositiveIntegerField(default=1000, help_text="jobs per day (IST); 0 = no limit")
    # Set by our team at signup, never by a request (so no request can aim our server at an
    # arbitrary address). Results are POSTed here when a job finishes.
    webhook_url = models.URLField(max_length=500, blank=True)
    webhook_secret_encrypted = models.TextField(blank=True, help_text="Fernet-encrypted HMAC secret")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = ApiClientManager()

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} ({self.slug})"

    @property
    def workspace(self):
        """This client's private namespace in the fetch engine (customers, files)."""
        return f"api-{self.pk}"

    def set_webhook_secret(self, raw):
        self.webhook_secret_encrypted = crypto.encrypt(raw) if raw else ""

    def webhook_secret(self):
        return crypto.decrypt(self.webhook_secret_encrypted) if self.webhook_secret_encrypted else ""


class ApiKey(models.Model):
    # Seen at most once a minute per key (see touch()).
    LAST_USED_RESOLUTION = timedelta(seconds=60)

    client = models.ForeignKey(ApiClient, on_delete=models.CASCADE, related_name="keys")
    name = models.CharField(max_length=100, blank=True, help_text="e.g. production, staging")
    prefix = models.CharField(max_length=16, unique=True)
    key_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"itr_live_{self.prefix}_… ({self.client.slug}{', revoked' if self.revoked_at else ''})"

    @property
    def is_revoked(self):
        return self.revoked_at is not None

    def touch(self, now=None):
        """Record use without a write on every request: one conditional UPDATE, at most once
        per LAST_USED_RESOLUTION. Concurrent requests never block each other on it."""
        now = now or timezone.now()
        type(self).objects.filter(pk=self.pk).filter(
            Q(last_used_at__isnull=True) | Q(last_used_at__lt=now - self.LAST_USED_RESOLUTION)
        ).update(last_used_at=now)
