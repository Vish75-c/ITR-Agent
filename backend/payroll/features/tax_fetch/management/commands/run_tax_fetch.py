"""The background worker: python manage.py run_tax_fetch [--once | --drain]

Picks queued runs one at a time (oldest first) and runs the agent for each.
No extra services: the queue is the FetchRun table in PostgreSQL.
"""

import os
import signal
import socket
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from ... import services
from ...worker import RunExecutor


def refuse_outside_docker(environ=os.environ):
    """TAX_FETCH_WORKER=docker (backend/.env) means only the Docker worker may take runs.

    Every worker polls the same queue, so a second worker on the Mac would take some of the
    runs. Headless Chrome on the Mac is refused by AIS (ais_access on every run it took,
    #122-#136), so it must not start. docker-compose.yml sets TAX_FETCH_IN_DOCKER=1."""
    if environ.get("TAX_FETCH_WORKER", "").strip() == "docker" and environ.get("TAX_FETCH_IN_DOCKER") != "1":
        raise CommandError(
            "TAX_FETCH_WORKER=docker in backend/.env: runs go to the Docker worker only "
            "(docker compose up -d --build worker). To run a worker here instead, remove that line.")


class Command(BaseCommand):
    help = "Process queued tax-fetch runs."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--once", action="store_true", help="process at most one run, then exit")
        mode.add_argument("--drain", action="store_true", help="process until the queue is empty, then exit")
        parser.add_argument("--name", default=f"worker@{socket.gethostname()}",
                            help="worker name (runs it left half-done are marked failed on restart)")

    def handle(self, *args, once=False, drain=False, name=None, **opts):
        refuse_outside_docker()
        executor = RunExecutor()
        recovered = executor.db(services.recover_abandoned_runs, name)
        if recovered:
            self.stdout.write(self.style.WARNING(f"Marked {recovered} abandoned run(s) as failed."))
        self.stdout.write(f"{name} watching the queue (Ctrl-C to stop)")
        poll = settings.TAX_FETCH["WORKER_POLL_SECONDS"]
        # SIGTERM (./stop.sh): finish the run in progress, then exit.
        stopping = {"flag": False}
        signal.signal(signal.SIGTERM, lambda *_: stopping.update(flag=True))
        try:
            while not stopping["flag"]:
                run = executor.claim_and_execute(name)
                if run is not None:
                    status = executor.db(lambda: type(run).objects.values_list("status", "error_code").get(pk=run.pk))
                    self.stdout.write(f"run {run.pk} {run.kind} {run.customer.pan}: {status[0]} {status[1]}".rstrip())
                    if once:
                        break
                    continue
                if once or drain:
                    break
                for _ in range(int(poll * 10)):
                    if stopping["flag"]:
                        break
                    time.sleep(0.1)
            if stopping["flag"]:
                self.stdout.write("stopping after the current run")
        except KeyboardInterrupt:
            self.stdout.write("stopping")
        finally:
            executor.shutdown()
