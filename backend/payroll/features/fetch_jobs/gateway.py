"""TaxFetchGateway: the FetchQueue / FetchReader ports implemented on the tax-fetch engine.

This module is the only place fetch_jobs touches tax-fetch models and services. Each client
company works in its own engine workspace (ApiClient.workspace), so its customers, passwords
and files are never shared with another client or with the staff app.

Locking (see the plan's race table):
  queue_fetch       tax_customer row lock: credentials + active-run check + queue are one
                    step (R1). The caller already holds the api_client lock (order: client,
                    then customer; never the other way round, so no deadlock).
  wipe / purge      tax_customer row lock, and only while no run is active (R6, R13).
"""

from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from payroll.features.tax_fetch import services as engine
from payroll.features.tax_fetch.models import (STAFF_WORKSPACE, AuditEvent, FetchedFile, FetchRun, FiledReturn,
                                               TaxCustomer, normalize_portal_url)

from . import errors
from .ports import FileInfo, QueuedRun, ReturnInfo, RunSnapshot

FILE_ACTIONS = (AuditEvent.Action.FILE_SAVED, AuditEvent.Action.FILE_UNCHANGED)


def api_portal_url():
    return normalize_portal_url(settings.PUBLIC_API["PORTAL_URL"])


class TaxFetchGateway:
    # ------------------------------------------------------------------ FetchQueue

    def queue_fetch(self, *, workspace, pan, password, consent_ref, run_kind, params, actor):
        if not workspace or workspace == STAFF_WORKSPACE:
            raise ValueError("The client API never works in the staff workspace.")
        if not transaction.get_connection().in_atomic_block:
            raise RuntimeError("queue_fetch must run inside the caller's transaction.")
        portal = api_portal_url()
        customer, created = TaxCustomer.objects.get_or_create(
            workspace=workspace, pan=pan, portal_url=portal,
            defaults={"password_encrypted": "", "consent_given_at": timezone.now()})
        customer = TaxCustomer.objects.select_for_update().get(pk=customer.pk)       # R1
        if customer.runs.filter(status__in=FetchRun.ACTIVE).exists():
            raise errors.job_in_progress()
        if created:
            engine.audit(AuditEvent.Action.CUSTOMER_ADDED, actor=actor, customer=customer, portal_url=portal)
        customer.consent_given_at, customer.consent_withdrawn_at = timezone.now(), None
        customer.consent_note = f"API consent ref: {consent_ref}"[:300]
        customer.save(update_fields=["consent_given_at", "consent_withdrawn_at", "consent_note", "updated_at"])
        engine.audit(AuditEvent.Action.CONSENT_GIVEN, actor=actor, customer=customer, note=customer.consent_note)
        engine.update_password(customer, password, actor=actor)      # also clears an old login block
        try:
            run = engine.request_run(customer, run_kind, actor=actor, fy=params.get("fy"),
                                     years=params.get("years") or 0)
        except engine.ServiceError as e:
            if e.code == "run_active":
                raise errors.job_in_progress() from e
            raise
        return QueuedRun(run_id=run.pk, customer_id=customer.pk)

    def wipe_password_if_idle(self, customer_id):
        with transaction.atomic():
            customer = TaxCustomer.objects.select_for_update().filter(pk=customer_id).first()
            if customer is None or customer.workspace == STAFF_WORKSPACE:
                return False                     # never touch a staff customer's saved password
            if customer.runs.filter(status__in=FetchRun.ACTIVE).exists():
                return False                     # a newer job is using it (R6)
            if customer.password_encrypted:
                customer.password_encrypted = ""
                customer.save(update_fields=["password_encrypted", "updated_at"])
            return True

    def purge_files_if(self, customer_id, still_due, *, actor, reason):
        with transaction.atomic():
            customer = TaxCustomer.objects.select_for_update().filter(pk=customer_id).first()
            if customer is None or customer.workspace == STAFF_WORKSPACE:
                return -1                        # staff files are kept as always
            if customer.runs.filter(status__in=FetchRun.ACTIVE).exists() or not still_due():
                return -1                        # a run may be writing or reusing them (R13)
            return engine.delete_customer_files(customer, actor=actor, reason=reason)

    # ----------------------------------------------------------------- FetchReader

    def snapshot(self, run_id):
        run = FetchRun.objects.filter(pk=run_id).first()
        if run is None:
            return None
        files = self._files(run)
        return RunSnapshot(
            customer_id=run.customer_id, status=run.status, stage=run.stage, started_at=run.started_at,
            finished_at=run.finished_at, error_code=run.error_code, error_message=run.error_message,
            summary=run.summary or {}, files=tuple(self._file_info(f) for f in files),
            returns=tuple(self._returns(run, files)))

    def file_path(self, run_id, file_id):
        f = next((f for f in self._files_of(run_id) if f.pk == file_id), None)
        if f is None:
            return None
        root = Path(settings.MEDIA_ROOT).resolve()
        path = (root / f.path).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            return None
        return path, path.name

    def record_download(self, run_id, file_id, actor):
        f = FetchedFile.objects.select_related("customer").get(pk=file_id)
        engine.audit(AuditEvent.Action.FILE_OPENED, actor=actor, customer=f.customer, file=f, via="api")

    # -------------------------------------------------------------------- helpers

    def _files_of(self, run_id):
        """Files a run produced, from its append-only audit rows (fetched_file.run moves to
        the newest run that saw the same file, so it cannot be used for this)."""
        seen, out = set(), []
        for ev in (AuditEvent.objects.filter(run_id=run_id, action__in=FILE_ACTIONS, file__isnull=False)
                   .select_related("file").order_by("id")):
            if ev.file_id not in seen:
                seen.add(ev.file_id)
                out.append(ev.file)
        return out

    def _files(self, run):
        return self._files_of(run.pk)

    @staticmethod
    def _file_info(f):
        return FileInfo(id=f.pk, kind=f.kind, period=f.period, filename=f.path.rsplit("/", 1)[-1],
                        size=f.size, sha256=f.sha256)

    @staticmethod
    def _returns(run, files):
        ids = {f.filed_return_id for f in files if f.filed_return_id}
        rows = FiledReturn.objects.filter(pk__in=ids) | FiledReturn.objects.filter(run=run)
        for r in rows.distinct().order_by("-assessment_year", "ack_no"):
            yield ReturnInfo(assessment_year=r.assessment_year, itr_form=r.itr_form, ack_no=r.ack_no,
                             filing_date=r.filing_date.isoformat() if r.filing_date else None,
                             filing_type=r.filing_type, status=r.status)
