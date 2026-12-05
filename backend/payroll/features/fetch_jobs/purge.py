"""PurgeExpiredFiles: delete API files 3 hours after the job finished.

Files are stored per taxpayer (one folder per client and PAN), so a taxpayer's files are
deleted when the latest finished job for them is past its window and no run is active.
Every job therefore keeps its files for at least 3 hours. Checked under the tax_customer
row lock, so a job submitted at the same moment either runs before the purge or
finds the files gone (R13). Safe with several purge processes: the second finds nothing due.
"""

import logging

from django.db import transaction
from django.utils import timezone

from payroll.features.api_access.principal import AuditActor

from .delete_files import mark_files_deleted
from .models import FetchJob
from .ports import FetchQueue

log = logging.getLogger("fetch_jobs")
RETENTION_ACTOR = AuditActor("api:retention")


class PurgeExpiredFiles:
    def __init__(self, queue: FetchQueue, clock=timezone.now):
        self.queue, self.clock = queue, clock

    def run_once(self):
        """Purge every taxpayer that is due. Returns the number of files deleted."""
        now = self.clock()
        due = (FetchJob.objects.filter(files_expire_at__lte=now, files_deleted_at__isnull=True, run__isnull=False)
               .values_list("run__customer_id", flat=True).distinct())
        total = 0
        for customer_id in list(due):
            total += self._purge(customer_id, now)
        return total

    def _purge(self, customer_id, now):
        def still_due():
            pending = FetchJob.objects.filter(run__customer_id=customer_id, files_deleted_at__isnull=True)
            return (pending.filter(files_expire_at__lte=now).exists()
                    and not pending.filter(files_expire_at__gt=now).exists())

        with transaction.atomic():
            deleted = self.queue.purge_files_if(customer_id, still_due, actor=RETENTION_ACTOR,
                                                reason="3-hour retention")
            if deleted < 0:
                return 0
            mark_files_deleted(customer_id, now, expired_by=now)
        log.info("Retention: deleted %s file(s) of customer %s", deleted, customer_id)
        return deleted
