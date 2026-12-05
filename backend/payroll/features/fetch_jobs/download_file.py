"""DownloadJobFile: one file of the caller's job, within the 3-hour window. Audited."""

from django.utils import timezone

from . import errors
from .lookup import find_job
from .ports import FetchReader


class DownloadJobFile:
    def __init__(self, reader: FetchReader, clock=timezone.now):
        self.reader = reader
        self.clock = clock

    def execute(self, principal, job_id, file_id):
        """(absolute path, file name) for the response."""
        job = find_job(principal, job_id)
        if job.files_deleted_at or (job.files_expire_at and job.files_expire_at <= self.clock()):
            raise errors.files_expired()
        found = self.reader.file_path(job.run_id, file_id) if job.run_id else None
        if found is None:
            raise errors.file_not_found()
        self.reader.record_download(job.run_id, file_id, principal.audit_actor)
        return found
