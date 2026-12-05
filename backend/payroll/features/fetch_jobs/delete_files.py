"""DeleteJobFiles: the client deletes a finished job's files now instead of waiting 3 hours.

Files are kept per taxpayer within the client's account, so this deletes every stored copy
of that taxpayer's files in the account (all of its jobs for the PAN are marked deleted)."""

from django.db import transaction
from django.utils import timezone

from . import errors
from .lookup import find_job
from .models import FetchJob
from .ports import FetchQueue, FetchReader


class DeleteJobFiles:
    def __init__(self, queue: FetchQueue, reader: FetchReader, clock=timezone.now):
        self.queue, self.reader, self.clock = queue, reader, clock

    def execute(self, principal, job_id):
        job = find_job(principal, job_id)
        if job.files_deleted_at:
            return 0
        snap = self.reader.snapshot(job.run_id) if job.run_id else None
        if snap is None:                      # the run is gone, and with it the file rows
            FetchJob.objects.filter(pk=job.pk).update(files_deleted_at=self.clock())
            return 0
        if snap.is_active:
            raise errors.job_in_progress()
        with transaction.atomic():
            deleted = self.queue.purge_files_if(snap.customer_id, lambda: True, actor=principal.audit_actor,
                                                reason="deleted by the client")
            if deleted < 0:                   # a new job for this PAN started meanwhile
                raise errors.job_in_progress()
            mark_files_deleted(snap.customer_id, self.clock())
        return deleted


def mark_files_deleted(customer_id, when, expired_by=None):
    """Mark the taxpayer's finished jobs as having no files any more."""
    jobs = FetchJob.objects.filter(run__customer_id=customer_id, files_deleted_at__isnull=True,
                                   finished_at__isnull=False)
    if expired_by is not None:
        jobs = jobs.filter(files_expire_at__lte=expired_by)
    return jobs.update(files_deleted_at=when)
