"""SubmitFetchJob: validate limits and queue one fetch, atomically.

One transaction, locks taken in the global order (api_client, then tax_customer):
  1. lock the api_client row             -> quota and idempotency are exact (R4, R5)
  2. same Idempotency-Key seen?          -> return that job, nothing new is queued
  3. daily quota                          -> 429 daily_quota_exceeded
  4. last job for this PAN rejected this very password?  -> 422, never resend it
  5. queue on the engine (locks tax_customer, checks for an active run: R1)
  6. insert the FetchJob
A failure anywhere rolls back everything: no half-created job, customer or run.
"""

import hmac
from dataclasses import dataclass

from django.db import IntegrityError, transaction

from payroll.features.api_access.models import ApiClient
from payroll.features.api_access.quota import DailyQuotaPolicy

from . import errors
from .fingerprint import password_fingerprint
from .models import FetchJob
from .ports import FetchQueue


class JobUsage:
    """api_access.quota.UsageCounter over FetchJob rows."""

    def jobs_since(self, client, since):
        return FetchJob.objects.filter(client=client, created_at__gte=since).count()


@dataclass(frozen=True)
class Submission:
    job: FetchJob
    created: bool       # False = an Idempotency-Key replay of an earlier job


class SubmitFetchJob:
    def __init__(self, queue: FetchQueue, quota: DailyQuotaPolicy = None):
        self.queue = queue
        self.quota = quota or DailyQuotaPolicy(JobUsage())

    def execute(self, principal, spec, data, idempotency_key=""):
        try:
            return self._submit(principal, spec, data, idempotency_key)
        except IntegrityError:
            # Backstop for R5 (the client lock already serialises one client's submissions).
            existing = self._existing(principal.client.pk, idempotency_key)
            if existing is None:
                raise
            return self._replay(existing, spec, data)

    def _submit(self, principal, spec, data, idempotency_key):
        pan, password = data["pan"], data["password"]
        with transaction.atomic():
            client = ApiClient.objects.lock(principal.client.pk)
            if not client.is_active:
                raise errors.client_disabled()
            existing = self._existing(client.pk, idempotency_key)
            if existing is not None:
                return self._replay(existing, spec, data)
            self.quota.ensure_within(client)
            fingerprint = password_fingerprint(pan, password)
            if self._rejected_before(client, pan, fingerprint):
                raise errors.wrong_password_reused()
            params = spec.params(data)
            queued = self.queue.queue_fetch(workspace=client.workspace, pan=pan, password=password,
                                            consent_ref=data["consent_ref"], run_kind=spec.run_kind,
                                            params=params, actor=principal.audit_actor)
            job = FetchJob.objects.create(client=client, service=spec.name, run_id=queued.run_id, pan=pan,
                                          reference_id=data.get("reference_id") or "",
                                          idempotency_key=idempotency_key, params=params,
                                          password_fingerprint=fingerprint)
        return Submission(job=job, created=True)

    @staticmethod
    def _existing(client_id, idempotency_key):
        if not idempotency_key:
            return None
        return FetchJob.objects.filter(client_id=client_id, idempotency_key=idempotency_key).first()

    @staticmethod
    def _replay(existing, spec, data):
        if existing.service != spec.name or existing.pan != data["pan"]:
            raise errors.idempotency_conflict()
        return Submission(job=existing, created=False)

    @staticmethod
    def _rejected_before(client, pan, fingerprint):
        """The latest finished job for this PAN kept its fingerprint only if the portal
        rejected the password (lifecycle clears it otherwise)."""
        last = (FetchJob.objects.filter(client=client, pan=pan, finished_at__isnull=False)
                .order_by("-finished_at").first())
        return bool(last and last.password_fingerprint
                    and hmac.compare_digest(last.password_fingerprint, fingerprint))
