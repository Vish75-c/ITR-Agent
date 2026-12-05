from .errors import job_not_found
from .models import FetchJob


def find_job(principal, job_id):
    """The caller's own job, or 404 (also for another client's job: its existence is not
    revealed)."""
    job = FetchJob.objects.filter(pk=job_id, client_id=principal.client.pk).first()
    if job is None:
        raise job_not_found()
    return job
