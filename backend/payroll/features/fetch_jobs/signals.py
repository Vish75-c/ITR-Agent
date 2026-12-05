"""job_finished(sender=FetchJob, job=<FetchJob>, payload=<dict>)

A client's job reached a final status. `payload` is its public shape (the GET /jobs/{id}
body), so subscribers (webhooks) need not know how jobs are stored. Sent with send_robust
from the engine worker's database thread: a failing receiver is logged, never raised.
"""

import logging

from django.dispatch import Signal

log = logging.getLogger("fetch_jobs")

job_finished = Signal()


def announce_job_finished(job, payload):
    for receiver, result in job_finished.send_robust(sender=type(job), job=job, payload=payload):
        if isinstance(result, Exception):
            log.error("job_finished receiver %r failed for job %s: %r", receiver, job.pk, result,
                      exc_info=(type(result), result, result.__traceback__))
