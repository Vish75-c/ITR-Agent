"""GetJob: the caller's job in its public shape."""

from .lookup import find_job
from .ports import FetchReader
from .presenter import JobPresenter


class GetJob:
    def __init__(self, reader: FetchReader, presenter: JobPresenter):
        self.reader = reader
        self.presenter = presenter

    def execute(self, principal, job_id):
        job = find_job(principal, job_id)
        return self.present(job)

    def present(self, job):
        snap = self.reader.snapshot(job.run_id) if job.run_id else None
        return self.presenter.present(job, snap)
