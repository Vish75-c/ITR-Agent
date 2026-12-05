"""The one public shape of a job: GET /jobs/{id} and the webhook body. Engine internals
(screenshots, worker names, LLM counts, raw crash text) never leave through here."""

from django.utils import timezone

PUBLIC_STATUS = {"queued": "queued", "running": "processing", "needs_you": "processing",
                 "done": "completed", "stopped": "failed", "failed": "failed"}
PUBLIC_FILE_KIND = {"ais": "ais_json", "ais_pdf": "ais_pdf", "itr_form": "itr_pdf", "itr_receipt": "itr_receipt",
                    "itr_json": "itr_json", "itr_form_json": "itr_pdf_from_json"}
# Codes whose engine message may carry internal detail (exception text): replaced.
OPAQUE_ERRORS = {"internal_error": "The fetch failed on our side. Submit the job again.",
                 "worker_restarted": "The fetch was interrupted on our side. Submit the job again.",
                 "password_unreadable": "The fetch failed on our side. Submit the job again."}


def _iso(dt):
    return timezone.localtime(dt).isoformat() if dt else None


class JobPresenter:
    def __init__(self, base_url=""):
        self.base_url = base_url.rstrip("/")

    def present(self, job, snap):
        """`snap` is the run's RunSnapshot, or None when the run no longer exists."""
        body = {"job_id": str(job.id), "service": job.service, "reference_id": job.reference_id or None,
                "pan": job.pan, "created_at": _iso(job.created_at)}
        if snap is None:
            return {**body, "status": "failed", "stage": None, "started_at": None, "finished_at": _iso(job.finished_at),
                    "result": None, "files": [], "files_expire_at": None, "files_deleted": True,
                    "error": {"code": "job_unavailable", "message": "This job's record was removed."}}
        deleted = job.files_deleted_at is not None
        return {**body,
                "status": PUBLIC_STATUS.get(snap.status, "processing"),
                "stage": snap.stage,
                "started_at": _iso(snap.started_at),
                "finished_at": _iso(snap.finished_at),
                "result": self._result(job.service, snap) if not snap.is_active else None,
                "files": [] if deleted else [self._file(job, f) for f in snap.files],
                "files_expire_at": _iso(job.files_expire_at),
                "files_deleted": deleted,
                "error": self._error(snap)}

    def links(self, job):
        return {"self": f"{self.base_url}/api/v1/jobs/{job.id}"}

    # ------------------------------------------------------------------ parts

    def _file(self, job, f):
        return {"id": f.id, "kind": PUBLIC_FILE_KIND.get(f.kind, f.kind), "period": f.period, "filename": f.filename,
                "size": f.size, "sha256": f.sha256,
                "download_url": f"{self.base_url}/api/v1/jobs/{job.id}/files/{f.id}"}

    @staticmethod
    def _error(snap):
        if snap.status not in ("stopped", "failed"):
            return None
        code = snap.error_code or "fetch_failed"
        return {"code": code, "message": OPAQUE_ERRORS.get(code) or snap.error_message or "The fetch did not finish."}

    def _result(self, service, snap):
        s = snap.summary or {}
        if service == "ais":
            return {"ais": self._ais(s)}
        if service == "filed_returns":
            return {"filed_returns": self._returns(s, snap)}
        return {"ais": self._ais(s.get("ais") or {}), "filed_returns": self._returns(s.get("filed_returns") or {}, snap)}

    @staticmethod
    def _ais(s):
        return {"years_fetched": list(s.get("years") or []), "not_fetched": list(s.get("failed") or [])}

    @staticmethod
    def _returns(s, snap):
        return {"returns": [{"assessment_year": r.assessment_year, "itr_form": r.itr_form, "ack_no": r.ack_no,
                             "filing_date": r.filing_date, "filing_type": r.filing_type, "status": r.status}
                            for r in snap.returns],
                "not_fetched": list(s.get("failed") or [])}
