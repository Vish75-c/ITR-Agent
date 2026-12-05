"""Domain events the tax-fetch engine announces. Other features subscribe; the engine never
imports them (it does not know who listens).

run_finished(sender=FetchRun, run=<FetchRun>)
    A run reached a final status (done, stopped or failed) and its row is saved. Sent with
    send_robust from the worker's database thread: a receiver that raises is logged and never
    stops the run from finishing. Receivers must be quick and must not call the agent.
"""

import logging

from django.dispatch import Signal

log = logging.getLogger("tax_fetch")

run_finished = Signal()


def announce_run_finished(run):
    """Tell subscribers that `run` finished. Receiver errors are logged, never raised."""
    for receiver, result in run_finished.send_robust(sender=type(run), run=run):
        if isinstance(result, Exception):
            log.error("run_finished receiver %r failed for run %s: %r", receiver, run.pk, result,
                      exc_info=(type(result), result, result.__traceback__))
