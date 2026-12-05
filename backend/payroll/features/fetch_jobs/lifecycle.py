"""What happens when the engine finishes a run that belongs to a client's job:

  1. the job is marked finished, its files expire 3 hours later;
  2. the password fingerprint is kept only if the portal rejected the password;
  3. the stored portal password is wiped (unless a newer job is using it: R6);
  4. job_finished is announced with the job's public shape (webhooks listen).

Runs on the engine worker's database thread through tax_fetch.signals.run_finished, which
is sent with send_robust: nothing here can stop the run from finishing.
"""

from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .fingerprint import REJECTED_CODES
from .gateway import TaxFetchGateway
from .models import FetchJob
from .ports import FetchQueue, FetchReader
from .presenter import JobPresenter
from .signals import announce_job_finished


class JobLifecycle:
    def __init__(self, queue: FetchQueue, reader: FetchReader, presenter: JobPresenter, retention: timedelta):
        self.queue, self.reader, self.presenter, self.retention = queue, reader, presenter, retention

    def run_finished(self, run):
        job = FetchJob.objects.filter(run_id=run.pk).select_related("client").first()
        if job is None:
            return None                       # a staff run: not ours
        finished = run.finished_at or timezone.now()
        keep_fingerprint = run.error_code in REJECTED_CODES
        FetchJob.objects.filter(pk=job.pk).update(
            finished_at=finished, files_expire_at=finished + self.retention,
            password_fingerprint=job.password_fingerprint if keep_fingerprint else "")
        job.refresh_from_db()
        self.queue.wipe_password_if_idle(run.customer_id)
        payload = self.presenter.present(job, self.reader.snapshot(run.pk))
        announce_job_finished(job, payload)
        return job


def default_lifecycle():
    gateway = TaxFetchGateway()
    return JobLifecycle(gateway, gateway, JobPresenter(settings.PUBLIC_API.get("BASE_URL", "")),
                        timedelta(seconds=settings.PUBLIC_API["FILE_RETENTION_SECONDS"]))


def on_run_finished(sender, run, **kwargs):
    default_lifecycle().run_finished(run)
