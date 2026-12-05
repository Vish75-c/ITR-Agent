"""python manage.py purge_job_files [--once]

Deletes client-API files 3 hours (PUBLIC_API FILE_RETENTION_SECONDS) after their job
finished. Runs every PURGE_INTERVAL_SECONDS until stopped; SIGTERM stops it after the
current pass. Several can run at once safely."""

import signal
import time

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import close_old_connections

from ...gateway import TaxFetchGateway
from ...purge import PurgeExpiredFiles


class Command(BaseCommand):
    help = "Delete client-API job files once their 3-hour window has passed."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="one pass, then exit")

    def handle(self, *args, once=False, **opts):
        purge = PurgeExpiredFiles(TaxFetchGateway())
        stopping = {"flag": False}
        signal.signal(signal.SIGTERM, lambda *_: stopping.update(flag=True))
        interval = settings.PUBLIC_API["PURGE_INTERVAL_SECONDS"]
        self.stdout.write(f"purging client-API files older than {settings.PUBLIC_API['FILE_RETENTION_SECONDS']} s")
        try:
            while not stopping["flag"]:
                close_old_connections()
                deleted = purge.run_once()
                if deleted:
                    self.stdout.write(f"deleted {deleted} file(s)")
                if once:
                    break
                for _ in range(int(interval * 10)):
                    if stopping["flag"]:
                        break
                    time.sleep(0.1)
        except KeyboardInterrupt:
            pass
