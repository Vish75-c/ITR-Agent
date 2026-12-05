"""FetchJob: the public face of one engine run for one client company."""

import uuid

from django.db import models
from django.db.models import Q

from payroll.features.api_access.models import ApiClient
from payroll.features.tax_fetch.models import FetchRun


class FetchJob(models.Model):
    class Service(models.TextChoices):
        AIS = "ais", "AIS"
        FILED_RETURNS = "filed_returns", "Filed returns"
        AIS_AND_FILED_RETURNS = "ais_and_filed_returns", "AIS + filed returns"

    # Random, so job ids cannot be guessed or counted by another client.
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    client = models.ForeignKey(ApiClient, on_delete=models.PROTECT, related_name="jobs")
    service = models.CharField(max_length=30, choices=Service.choices)
    run = models.OneToOneField(FetchRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="api_job")
    pan = models.CharField(max_length=10)
    reference_id = models.CharField(max_length=100, blank=True, help_text="the client's own id, echoed back")
    idempotency_key = models.CharField(max_length=100, blank=True)
    params = models.JSONField(default=dict, blank=True)
    # Keyed HMAC of (PAN, password), kept only while the job is running, or after the portal
    # rejected it, so the same wrong password is never sent again (repeated wrong passwords lock
    # the taxpayer's portal account). Cleared when the job ends any other way.
    password_fingerprint = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    files_expire_at = models.DateTimeField(null=True, blank=True, db_index=True)
    files_deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["client", "created_at"]), models.Index(fields=["client", "pan"])]
        constraints = [models.UniqueConstraint(fields=["client", "idempotency_key"], condition=~Q(idempotency_key=""),
                                               name="uniq_job_idempotency_key_per_client")]

    def __str__(self):
        return f"{self.service} {self.pan} ({self.client.slug}) {self.id}"
