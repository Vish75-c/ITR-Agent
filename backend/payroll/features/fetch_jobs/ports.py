"""What fetch_jobs needs from the engine that runs fetches, as two small interfaces.

Use cases depend on these, not on the tax-fetch models, so the engine can change (or be
replaced by a fake in tests) without touching them. gateway.TaxFetchGateway implements both.
"""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, Protocol

ACTIVE_STATUSES = ("queued", "running", "needs_you")


@dataclass(frozen=True)
class QueuedRun:
    run_id: int
    customer_id: int


@dataclass(frozen=True)
class FileInfo:
    id: int
    kind: str           # engine kind: ais, ais_pdf, itr_form, itr_receipt, itr_json, itr_form_json
    period: str
    filename: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ReturnInfo:
    assessment_year: str
    itr_form: str
    ack_no: str
    filing_date: Optional[str]
    filing_type: str
    status: str


@dataclass(frozen=True)
class RunSnapshot:
    customer_id: int
    status: str         # queued | running | needs_you | done | stopped | failed
    stage: str
    started_at: Optional[datetime]
    finished_at: Optional[datetime]
    error_code: str
    error_message: str
    summary: dict
    files: tuple = ()
    returns: tuple = ()

    @property
    def is_active(self):
        return self.status in ACTIVE_STATUSES


class FetchQueue(Protocol):
    def queue_fetch(self, *, workspace: str, pan: str, password: str, consent_ref: str, run_kind: str,
                    params: dict, actor) -> QueuedRun:
        """Store the credentials and queue a run, in the caller's transaction. Raises
        JobError('job_in_progress') if this workspace already has an active run for the PAN."""

    def wipe_password_if_idle(self, customer_id: int) -> bool:
        """Forget the stored password unless a run for this customer is active."""

    def purge_files_if(self, customer_id: int, still_due: Callable[[], bool], *, actor, reason: str) -> int:
        """Delete the customer's files if no run is active and still_due() holds, both checked
        under the customer's row lock. Returns the number of files deleted, or -1 if skipped."""


class FetchReader(Protocol):
    def snapshot(self, run_id: int) -> Optional[RunSnapshot]:
        """The run's state and outputs, or None if the run no longer exists."""

    def file_path(self, run_id: int, file_id: int) -> Optional[tuple[Path, str]]:
        """(absolute path, file name) of a file this run produced, or None."""

    def record_download(self, run_id: int, file_id: int, actor) -> None:
        """Audit that the client downloaded a file."""
