"""Test helpers: a client with a key, and a stand-in for the worker finishing a run."""

import hashlib
from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework.test import APIClient

from payroll.features.api_access import registration
from payroll.features.tax_fetch import services as engine
from payroll.features.tax_fetch.models import AuditEvent, FetchedFile, FetchRun, FiledReturn
from payroll.features.tax_fetch.signals import announce_run_finished

PAN = "ABCDE1234F"
BODY = {"pan": PAN, "password": "Secret@123", "consent_ref": "CNS-1", "reference_id": "loan-1"}
AIS_PDF = ("ais_pdf", "FY2025-26", "AIS_20261206.pdf", b"%PDF-1.4 sample ais")


def make_client(slug="quickloan", **limits):
    reg = registration.register_client(name=slug.title(), slug=slug, **limits)
    _, new = registration.issue_key(reg.client)
    return reg.client, new.raw


def http(raw):
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    return c


def submit(raw, service="ais", body=None, key=None, **extra):
    headers = {"HTTP_IDEMPOTENCY_KEY": key} if key else {}
    return http(raw).post(f"/api/v1/{service}", {**BODY, **(body or {})}, format="json", **headers, **extra)


def finish(run_id, *, status="done", error_code="", error_message="", files=(AIS_PDF,), summary=None,
           returns=(), at=None):
    """Do what the worker does when a run ends: store files (with their audit rows), save the
    final status, announce run_finished."""
    run = FetchRun.objects.select_related("customer").get(pk=run_id)
    customer = run.customer
    for kind, period, name, content in files:
        path = customer.files_dir / period / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        rel = str(path.relative_to(settings.MEDIA_ROOT))
        file, _ = FetchedFile.objects.get_or_create(
            path=rel, defaults={"customer": customer, "run": run, "kind": kind, "period": period,
                                "size": len(content), "sha256": hashlib.sha256(content).hexdigest()})
        engine.audit(AuditEvent.Action.FILE_SAVED, run=run, file=file)
    for r in returns:
        FiledReturn.objects.update_or_create(customer=customer, ack_no=r["ack_no"],
                                             defaults={"pan": customer.pan, "run": run, **r})
    at = at or timezone.now()
    run.status, run.stage = status, ("done" if status == "done" else run.stage)
    run.started_at, run.finished_at = at - timedelta(seconds=80), at
    run.error_code, run.error_message = error_code, error_message
    run.summary = summary if summary is not None else {"years": ["2025-26"], "files": len(files), "failed": []}
    run.save()
    announce_run_finished(run)
    return run
