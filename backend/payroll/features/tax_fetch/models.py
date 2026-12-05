"""Database records for the tax-fetch feature.

TaxCustomer   a taxpayer we may fetch for (consent recorded, password encrypted)
FetchRun      one queued/running/finished agent run; the worker picks these up in order
RunStep       each step of a run as it happens (for the live run screen)
HumanRequest  "Needs you": a CAPTCHA or OTP a person has to type for a waiting run
FiledReturn   one row per filed ITR seen on View Filed Returns
FetchedFile   one row per stored file (old versions are kept as their own rows)
AuditEvent    append-only log: who started what, what was downloaded or opened, file hashes
"""

import re
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from . import crypto


def default_portal_url():
    return settings.TAX_FETCH["PORTAL_URL"].rstrip("/")


def normalize_portal_url(url):
    """'https://Demo.example.com/' -> 'https://demo.example.com'. Only http(s) with a host."""
    url = (url or "").strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValidationError("Enter the website address, starting with http:// or https://")
    netloc = parts.hostname.lower() + (f":{parts.port}" if parts.port else "")
    return f"{parts.scheme}://{netloc}{parts.path.rstrip('/')}"


def portal_slug(url):
    parts = urlsplit(url)
    return re.sub(r"[^a-z0-9.-]+", "-", f"{parts.hostname}{'-' + str(parts.port) if parts.port else ''}"
                  f"{parts.path}".lower()).strip("-")


STAFF_WORKSPACE = ""   # customers added in the staff app; other workspaces belong to other features


def workspace_dir_name(workspace):
    """A workspace name as a single safe folder name ('api-7' stays 'api-7')."""
    name = re.sub(r"[^a-z0-9-]+", "-", workspace.lower()).strip("-")
    if not name:
        raise ValueError(f"Workspace {workspace!r} has no usable folder name.")
    return name


class TaxCustomer(models.Model):
    # Who this customer record belongs to. "" = the staff app (every existing row). Another
    # feature (e.g. the client API) uses its own workspace, so the same PAN can exist once per
    # workspace with its own password and files, never shared.
    workspace = models.CharField(max_length=50, blank=True, default=STAFF_WORKSPACE, db_default=STAFF_WORKSPACE,
                                 db_index=True)
    pan = models.CharField(max_length=10)
    name = models.CharField(max_length=200, blank=True, help_text="read from the portal after login")
    # The (mock) e-filing website this taxpayer's account lives on; the agent launches here.
    portal_url = models.CharField(max_length=300, default=default_portal_url)
    password_encrypted = models.TextField(help_text="Fernet-encrypted portal password")
    consent_given_at = models.DateTimeField(null=True, blank=True)
    consent_note = models.CharField(max_length=300, blank=True)
    consent_withdrawn_at = models.DateTimeField(null=True, blank=True)
    # Set after a wrong password / lockout: we never retry until someone updates the password.
    login_blocked = models.BooleanField(default=False)
    login_blocked_reason = models.CharField(max_length=300, blank=True)
    last_fetched_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "portal_url"]
        constraints = [models.UniqueConstraint(fields=["workspace", "pan", "portal_url"],
                                               name="uniq_pan_per_portal_per_workspace")]

    def __str__(self):
        return f"{self.name or 'name not read yet'} ({self.pan})"

    @property
    def is_default_portal(self):
        return self.portal_url == default_portal_url()

    @property
    def media_dir(self):
        """Root folder for this customer's portal: the plan's layout for the local portal,
        a per-website subfolder for any other, so one PAN on two websites never mixes files.
        A non-staff workspace gets its own subtree (workspaces/<name>/...), so the same PAN in
        two workspaces never shares a file; the staff workspace keeps the original paths."""
        base = Path(settings.TAX_FETCH["MEDIA_DIR"])
        if self.workspace:
            base = base / "workspaces" / workspace_dir_name(self.workspace)
        return base if self.is_default_portal else base / "portals" / portal_slug(self.portal_url)

    @property
    def files_dir(self):
        return self.media_dir / self.pan

    def set_portal_password(self, raw):
        self.password_encrypted = crypto.encrypt(raw)

    def portal_password(self):
        return crypto.decrypt(self.password_encrypted)

    @property
    def has_consent(self):
        return self.consent_given_at is not None and self.consent_withdrawn_at is None


class FetchRun(models.Model):
    class Kind(models.TextChoices):
        AIS = "ais", "Fetch AIS"
        FILED_RETURNS = "filed_returns", "Fetch filed returns"
        BOTH = "both", "Fetch AIS + filed returns"

    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        NEEDS_YOU = "needs_you", "Needs you"
        DONE = "done", "Done"
        STOPPED = "stopped", "Stopped"      # the agent stopped on purpose (see error_code)
        FAILED = "failed", "Failed"         # unexpected error

    class Stage(models.TextChoices):         # the run screen's progress line
        QUEUED = "queued", "Queued"
        LOGGING_IN = "logging_in", "Logging in"
        OPENING = "opening", "Opening AIS / View Filed Returns"
        CAPTCHA = "captcha", "CAPTCHA"
        DOWNLOADING = "downloading", "Downloading"
        CHECKING = "checking", "Checking"
        DONE = "done", "Done"

    ACTIVE = (Status.QUEUED, Status.RUNNING, Status.NEEDS_YOU)

    customer = models.ForeignKey(TaxCustomer, on_delete=models.CASCADE, related_name="runs")
    portal_url = models.CharField(max_length=300, blank=True, help_text="website the run went to")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    params = models.JSONField(default=dict, blank=True)   # {"fy": "2025-26"} or {"years": 3}
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.QUEUED, db_index=True)
    stage = models.CharField(max_length=20, choices=Stage.choices, default=Stage.QUEUED)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="tax_fetch_runs")
    worker = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error_code = models.CharField(max_length=50, blank=True)
    error_message = models.TextField(blank=True)
    screenshot_path = models.CharField(max_length=500, blank=True)
    llm_calls = models.PositiveIntegerField(default=0)
    summary = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Run {self.pk} {self.kind} {self.customer.pan} [{self.status}]"

    @property
    def seconds(self):
        if self.started_at and self.finished_at:
            return round((self.finished_at - self.started_at).total_seconds(), 2)
        return None


class RunStep(models.Model):
    run = models.ForeignKey(FetchRun, on_delete=models.CASCADE, related_name="steps")
    step = models.CharField(max_length=50)
    status = models.CharField(max_length=20)     # running | done | ok | retry | stopped | failed
    detail = models.TextField(blank=True)
    seconds = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]


class HumanRequest(models.Model):
    class Kind(models.TextChoices):
        CAPTCHA = "captcha", "CAPTCHA"
        OTP = "otp", "OTP"

    class Status(models.TextChoices):
        WAITING = "waiting", "Waiting"
        ANSWERED = "answered", "Answered"
        USED = "used", "Used"
        EXPIRED = "expired", "Expired"

    run = models.ForeignKey(FetchRun, on_delete=models.CASCADE, related_name="human_requests")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    prompt = models.CharField(max_length=300)
    image = models.BinaryField(null=True, blank=True)   # CAPTCHA image (PNG)
    # Held only until the worker reads it, then wiped.
    answer = models.CharField(max_length=50, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.WAITING, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    answered_at = models.DateTimeField(null=True, blank=True)
    answered_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["created_at"]

    @property
    def is_open(self):
        return self.status == self.Status.WAITING and self.expires_at > timezone.now()


class FiledReturn(models.Model):
    customer = models.ForeignKey(TaxCustomer, on_delete=models.CASCADE, related_name="filed_returns")
    pan = models.CharField(max_length=10)
    assessment_year = models.CharField(max_length=7)
    itr_form = models.CharField(max_length=10)
    filing_type = models.CharField(max_length=20, blank=True)
    filing_date = models.DateField(null=True, blank=True)
    ack_no = models.CharField(max_length=20)
    status = models.CharField(max_length=100, blank=True)
    run = models.ForeignKey(FetchRun, null=True, blank=True, on_delete=models.SET_NULL,
                            related_name="filed_returns", help_text="the run that last read this card")
    first_seen_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-assessment_year"]
        constraints = [models.UniqueConstraint(fields=["customer", "ack_no"], name="uniq_return_ack")]

    def __str__(self):
        return f"{self.pan} AY {self.assessment_year} {self.itr_form} {self.ack_no}"


class FetchedFile(models.Model):
    class Kind(models.TextChoices):
        AIS = "ais", "AIS (JSON)"
        AIS_PDF = "ais_pdf", "AIS (PDF)"
        ITR_FORM = "itr_form", "Filed ITR (PDF)"
        ITR_RECEIPT = "itr_receipt", "ITR-V receipt (PDF)"
        ITR_JSON = "itr_json", "Filed return data (JSON)"
        ITR_FORM_JSON = "itr_form_json", "Filed ITR (PDF built from the JSON)"

    customer = models.ForeignKey(TaxCustomer, on_delete=models.CASCADE, related_name="files")
    run = models.ForeignKey(FetchRun, null=True, blank=True, on_delete=models.SET_NULL, related_name="files")
    filed_return = models.ForeignKey(FiledReturn, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="files")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    period = models.CharField(max_length=10, help_text="FY2025-26 or AY2026-27")
    path = models.CharField(max_length=500, unique=True, help_text="relative to MEDIA_ROOT")
    portal_filename = models.CharField(max_length=200, blank=True)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64, db_index=True)
    downloaded_at = models.DateTimeField(default=timezone.now, help_text="first stored (unchanged since)")
    last_confirmed_at = models.DateTimeField(default=timezone.now, help_text="last fetch that saw this content")

    class Meta:
        ordering = ["-downloaded_at"]

    def __str__(self):
        return self.path

    @property
    def absolute_path(self):
        return settings.MEDIA_ROOT / self.path


class AuditEvent(models.Model):
    class Action(models.TextChoices):
        CUSTOMER_ADDED = "customer_added"
        PORTAL_CHANGED = "portal_changed"
        NAME_FROM_PORTAL = "name_from_portal"
        CONSENT_GIVEN = "consent_given"
        CONSENT_WITHDRAWN = "consent_withdrawn"
        PASSWORD_UPDATED = "password_updated"
        LOGIN_BLOCKED = "login_blocked"
        RUN_REQUESTED = "run_requested"
        RUN_STARTED = "run_started"
        RUN_FINISHED = "run_finished"
        HUMAN_ANSWERED = "human_answered"
        FILE_SAVED = "file_saved"
        FILE_UNCHANGED = "file_unchanged"
        FILE_OPENED = "file_opened"
        FILES_DELETED = "files_deleted"
        CUSTOMER_DELETED = "customer_deleted"

    at = models.DateTimeField(default=timezone.now, db_index=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    actor_label = models.CharField(max_length=150, help_text="username, or 'worker'")
    action = models.CharField(max_length=30, choices=Action.choices)
    # Plain copies too, so the log still reads correctly after a customer or run is deleted.
    pan = models.CharField(max_length=10, blank=True)
    customer = models.ForeignKey(TaxCustomer, null=True, blank=True, on_delete=models.SET_NULL)
    run = models.ForeignKey(FetchRun, null=True, blank=True, on_delete=models.SET_NULL)
    file = models.ForeignKey(FetchedFile, null=True, blank=True, on_delete=models.SET_NULL)
    file_path = models.CharField(max_length=500, blank=True)
    sha256 = models.CharField(max_length=64, blank=True)
    detail = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-at", "-id"]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValueError("Audit events are append-only.")
        super().save(*args, **kwargs)
