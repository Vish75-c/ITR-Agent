"""Business rules for tax-fetch, used by the API, the admin and the worker."""

import shutil
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from .models import (STAFF_WORKSPACE, AuditEvent, FetchedFile, FetchRun, HumanRequest, TaxCustomer,
                     default_portal_url, normalize_portal_url)
from .signals import announce_run_finished


def _portal(url):
    try:
        return normalize_portal_url(url or default_portal_url())
    except ValidationError as e:
        raise ServiceError("bad_portal_url", e.messages[0]) from e


class ServiceError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def audit(action, *, actor=None, customer=None, run=None, file=None, **detail):
    return AuditEvent.objects.create(
        action=action,
        actor=actor if getattr(actor, "is_authenticated", False) else None,
        actor_label=getattr(actor, "username", None) or "worker",
        customer=customer or (run.customer if run else None),
        pan=(customer or (run.customer if run else None)).pan if (customer or run) else "",
        run=run,
        file=file,
        file_path=file.path if file else "",
        sha256=file.sha256 if file else "",
        detail=detail,
    )


# ----------------------------------------------------------------- customers

NO_CONSENT_NEEDED = "Not required: fictional test account on a mock portal"


def consent_required():
    return settings.TAX_FETCH.get("REQUIRE_CONSENT", False)


def add_customer(*, pan, password, name="", consent_note="", portal_url=None, actor=None):
    """`name` may be blank: the agent fills it in from the portal after its first login."""
    pan = pan.strip().upper()
    portal = _portal(portal_url)
    if TaxCustomer.objects.filter(workspace=STAFF_WORKSPACE, pan=pan, portal_url=portal).exists():
        raise ServiceError("duplicate_pan", f"{pan} is already a customer on {portal}.")
    consent_note = (consent_note or "").strip()
    if not consent_note:
        if consent_required():
            raise ServiceError("consent_required", "Record how the taxpayer gave consent.")
        consent_note = NO_CONSENT_NEEDED
    with transaction.atomic():
        c = TaxCustomer(pan=pan, name=(name or "").strip(), portal_url=portal, consent_given_at=timezone.now(),
                        consent_note=consent_note)
        c.set_portal_password(password)
        c.save()
        audit(AuditEvent.Action.CUSTOMER_ADDED, actor=actor, customer=c, portal_url=portal)
        audit(AuditEvent.Action.CONSENT_GIVEN, actor=actor, customer=c, note=c.consent_note)
    return c


def update_password(customer, password, actor=None):
    """A new password also clears a login block (someone checked it)."""
    customer.set_portal_password(password)
    customer.login_blocked = False
    customer.login_blocked_reason = ""
    customer.save()
    audit(AuditEvent.Action.PASSWORD_UPDATED, actor=actor, customer=customer)


def sync_name_from_portal(customer, name):
    """The portal is the source of truth for the taxpayer's name."""
    name = (name or "").strip()
    if name and name != customer.name:
        old = customer.name
        type(customer).objects.filter(pk=customer.pk).update(name=name)
        customer.name = name
        audit(AuditEvent.Action.NAME_FROM_PORTAL, customer=customer, old=old, new=name)


def change_portal(customer, portal_url, actor=None):
    """Point a customer at another website. Clears a login block (it was for the old site)."""
    portal = _portal(portal_url)
    if portal == customer.portal_url:
        return customer
    if (TaxCustomer.objects.filter(workspace=customer.workspace, pan=customer.pan, portal_url=portal)
            .exclude(pk=customer.pk).exists()):
        raise ServiceError("duplicate_pan", f"{customer.pan} is already a customer on {portal}.")
    if customer.runs.filter(status__in=FetchRun.ACTIVE).exists():
        raise ServiceError("run_active", "Wait for the current run to finish before changing the website.")
    old = customer.portal_url
    customer.portal_url = portal
    customer.login_blocked = False
    customer.login_blocked_reason = ""
    customer.save()
    audit(AuditEvent.Action.PORTAL_CHANGED, actor=actor, customer=customer, old=old, new=portal)
    return customer


def block_login(customer, reason):
    customer.login_blocked = True
    customer.login_blocked_reason = reason[:300]
    customer.save(update_fields=["login_blocked", "login_blocked_reason", "updated_at"])
    audit(AuditEvent.Action.LOGIN_BLOCKED, customer=customer, reason=reason)


def delete_customer_files(customer, actor=None, reason=""):
    """Delete every stored file for this taxpayer (disk and rows)."""
    files = list(customer.files.all())
    folder = customer.files_dir.resolve()
    if folder.is_relative_to(settings.TAX_FETCH["MEDIA_DIR"].resolve()) and folder.exists():
        shutil.rmtree(folder)
    customer.files.all().delete()
    audit(AuditEvent.Action.FILES_DELETED, actor=actor, customer=customer, count=len(files), reason=reason)
    return len(files)


def withdraw_consent(customer, actor=None):
    with transaction.atomic():
        customer.consent_withdrawn_at = timezone.now()
        customer.save(update_fields=["consent_withdrawn_at", "updated_at"])
        customer.runs.filter(status=FetchRun.Status.QUEUED).update(
            status=FetchRun.Status.STOPPED, error_code="consent_withdrawn",
            error_message="Consent withdrawn before the run started.", finished_at=timezone.now())
        audit(AuditEvent.Action.CONSENT_WITHDRAWN, actor=actor, customer=customer)
    return delete_customer_files(customer, actor=actor, reason="consent withdrawn")


def delete_customer(customer, actor=None):
    pan = customer.pan
    delete_customer_files(customer, actor=actor, reason="customer removed")
    audit(AuditEvent.Action.CUSTOMER_DELETED, actor=actor, customer=customer)
    customer.delete()
    return pan


# ---------------------------------------------------------------------- runs

def request_run(customer, kind, *, actor=None, fy=None, years=0):
    if not customer.has_consent:
        raise ServiceError("no_consent", "This taxpayer has not given consent (or withdrew it).")
    if customer.login_blocked:
        raise ServiceError("login_blocked", f"Login is blocked: {customer.login_blocked_reason} "
                           "Update the password before trying again.")
    if kind not in FetchRun.Kind.values:
        raise ServiceError("bad_kind", f"Unknown run kind {kind!r}.")
    if kind == FetchRun.Kind.AIS:
        params = {"fy": fy}
    elif kind == FetchRun.Kind.FILED_RETURNS:
        params = {"years": int(years)}
    else:                                       # both: AIS (by year) and filed returns (by year)
        params = {"fy": fy, "years": int(years)}
    with transaction.atomic():
        # One active run per taxpayer: two browsers logging in at once looks like an attack.
        TaxCustomer.objects.select_for_update().get(pk=customer.pk)
        if customer.runs.filter(status__in=FetchRun.ACTIVE).exists():
            raise ServiceError("run_active", "A run for this taxpayer is already queued or running.")
        run = FetchRun.objects.create(customer=customer, kind=kind, params=params, portal_url=customer.portal_url,
                                      requested_by=actor if getattr(actor, "is_authenticated", False) else None)
        audit(AuditEvent.Action.RUN_REQUESTED, actor=actor, run=run, kind=kind, params=params,
              portal_url=customer.portal_url)
    return run


# Runs holding a portal session right now.
IN_FLIGHT = (FetchRun.Status.RUNNING, FetchRun.Status.NEEDS_YOU)
# Postgres advisory-lock key that serialises claims (any constant unique to this purpose).
CLAIM_LOCK_KEY = 0x7A5F_0001


def _serialise_claims():
    """Hold a transaction-scoped advisory lock: one claim at a time across all workers, so
    the 'is this PAN already in flight?' check below cannot race with another claim."""
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [CLAIM_LOCK_KEY])


def claim_next_run(worker_name):
    """Take the oldest queued run whose taxpayer is not already in flight.

    The portal allows one session per PAN: two workspaces (e.g. the staff app and an API
    client) fetching the same PAN at once would log each other out. Such a run is skipped
    (left queued) until the other one finishes. Claims are serialised by an advisory lock,
    and SKIP LOCKED keeps workers from ever taking the same row."""
    with transaction.atomic():
        _serialise_claims()
        in_flight = FetchRun.objects.filter(status__in=IN_FLIGHT, customer__pan=OuterRef("customer__pan"),
                                            customer__portal_url=OuterRef("customer__portal_url"))
        run = (FetchRun.objects.select_for_update(skip_locked=True, of=("self",))
               .filter(status=FetchRun.Status.QUEUED).exclude(Exists(in_flight))
               .order_by("created_at", "id").first())
        if run is None:
            return None
        run.status = FetchRun.Status.RUNNING
        run.stage = FetchRun.Stage.LOGGING_IN
        run.worker = worker_name
        run.started_at = timezone.now()
        run.save(update_fields=["status", "stage", "worker", "started_at"])
    audit(AuditEvent.Action.RUN_STARTED, run=run, worker=worker_name)
    return run


def recover_abandoned_runs(worker_name):
    """Runs left 'running' by a worker that died are marked failed (never silently re-run)."""
    stale = FetchRun.objects.filter(status__in=[FetchRun.Status.RUNNING, FetchRun.Status.NEEDS_YOU],
                                    worker=worker_name)
    n = 0
    for run in stale:
        run.status = FetchRun.Status.FAILED
        run.error_code = "worker_restarted"
        run.error_message = "The worker stopped while this run was in progress."
        run.finished_at = timezone.now()
        run.save()
        run.human_requests.filter(status=HumanRequest.Status.WAITING).update(status=HumanRequest.Status.EXPIRED)
        audit(AuditEvent.Action.RUN_FINISHED, run=run, status=run.status, error_code=run.error_code)
        announce_run_finished(run)
        n += 1
    return n


# --------------------------------------------------------------- needs you

def open_human_request(run, kind, prompt, image=None):
    timeout = settings.TAX_FETCH["HUMAN_TIMEOUT_SECONDS"][kind]
    return HumanRequest.objects.create(run=run, kind=kind, prompt=prompt, image=image,
                                       expires_at=timezone.now() + timedelta(seconds=timeout))


def answer_human_request(request_id, answer, actor=None):
    answer = (answer or "").strip()
    if not answer:
        raise ServiceError("empty_answer", "Type the answer first.")
    with transaction.atomic():
        hr = HumanRequest.objects.select_for_update().select_related("run").get(pk=request_id)
        if not hr.is_open:
            raise ServiceError("request_closed", "This request has already been answered or has expired.")
        hr.answer = answer
        hr.status = HumanRequest.Status.ANSWERED
        hr.answered_at = timezone.now()
        hr.answered_by = actor if getattr(actor, "is_authenticated", False) else None
        hr.save()
        audit(AuditEvent.Action.HUMAN_ANSWERED, actor=actor, run=hr.run, kind=hr.kind)
    return hr


def take_human_answer(request_id):
    """Worker side: return the answer once given (and wipe it), or None while waiting.

    Raises ServiceError("human_timeout") once the request expires.
    """
    with transaction.atomic():
        hr = HumanRequest.objects.select_for_update().get(pk=request_id)
        if hr.status == HumanRequest.Status.ANSWERED:
            answer = hr.answer
            hr.answer = ""                      # do not keep CAPTCHA/OTP answers around
            hr.status = HumanRequest.Status.USED
            hr.save(update_fields=["answer", "status"])
            return answer
        if hr.expires_at <= timezone.now():
            hr.status = HumanRequest.Status.EXPIRED
            hr.save(update_fields=["status"])
            raise ServiceError("human_timeout", f"Nobody answered the {hr.kind} request in time.")
        return None
