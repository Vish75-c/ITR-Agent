"""Runs one FetchRun with the Playwright agent and records everything in the database.

All ORM calls go through a single dedicated DB thread: Playwright's sync API keeps an
event loop on the browser thread, and Django refuses database access from a thread
with a running event loop.
"""

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from datetime import timezone as dt_timezone
from pathlib import Path

from django.conf import settings
from django.db import close_old_connections, connections
from django.utils import timezone

from . import services
from .agent import TaxPortalAgent
from .config import AgentConfig, Credentials
from .errors import AgentStopped
from .models import AuditEvent, FetchedFile, FetchRun, FiledReturn, HumanRequest, RunStep
from .navigator import make_navigator
from .signals import announce_run_finished

log = logging.getLogger("tax_fetch")

# agent step name -> run screen stage
STAGE_FOR_STEP = {
    "start": FetchRun.Stage.LOGGING_IN, "login": FetchRun.Stage.LOGGING_IN, "otp": FetchRun.Stage.LOGGING_IN,
    "open_ais": FetchRun.Stage.OPENING, "open_returns": FetchRun.Stage.OPENING, "llm": FetchRun.Stage.OPENING,
    "select_fy": FetchRun.Stage.OPENING, "read_returns": FetchRun.Stage.OPENING,
    "activity_history": FetchRun.Stage.OPENING,
    "captcha": FetchRun.Stage.CAPTCHA,
    "download": FetchRun.Stage.DOWNLOADING,
    "check": FetchRun.Stage.CHECKING, "saved": FetchRun.Stage.CHECKING,
}
FILE_KIND = {"ais": FetchedFile.Kind.AIS, "ais_pdf": FetchedFile.Kind.AIS_PDF, "itr_form": FetchedFile.Kind.ITR_FORM,
             "itr_receipt": FetchedFile.Kind.ITR_RECEIPT, "itr_json": FetchedFile.Kind.ITR_JSON,
             "itr_form_json": FetchedFile.Kind.ITR_FORM_JSON}
# A failed login is never retried automatically (plan: section 8).
BLOCKING_CODES = {"wrong_password", "account_locked", "unknown_pan"}


def _media_relative(path):
    return str(Path(path).resolve().relative_to(Path(settings.MEDIA_ROOT).resolve()))


class RunExecutor:
    def __init__(self, navigator_factory=None, config_overrides=None, human_poll_seconds=1.0):
        self.navigator_factory = navigator_factory or (lambda: make_navigator(settings.TAX_FETCH["LLM"]))
        self.config_overrides = config_overrides or {}
        self.human_poll_seconds = human_poll_seconds
        self._db_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tax-fetch-db")

    # ----------------------------------------------------------------- DB thread

    def db(self, fn, *args, **kwargs):
        def call():
            close_old_connections()
            return fn(*args, **kwargs)
        return self._db_pool.submit(call).result()

    def shutdown(self):
        self._db_pool.submit(connections.close_all).result()
        self._db_pool.shutdown()

    # ------------------------------------------------------------------- one run

    def claim_and_execute(self, worker_name):
        run = self.db(services.claim_next_run, worker_name)
        if run is None:
            return None
        self.execute(run)
        return run

    def execute(self, run):
        tf = settings.TAX_FETCH
        customer = self.db(lambda: run.customer)
        try:
            password = self.db(customer.portal_password)
        except Exception as e:  # undecryptable password: a config problem, not a portal one
            return self._finish(run, FetchRun.Status.FAILED, error_code="password_unreadable", error_message=str(e))
        if not self.db(lambda: customer.has_consent):
            return self._finish(run, FetchRun.Status.STOPPED, error_code="no_consent",
                                error_message="Consent missing or withdrawn.")

        # Each customer lives on one website; their files go under that website's folder.
        portal = run.portal_url or customer.portal_url
        options = {"portal_url": portal, "media_dir": self.db(lambda: customer.media_dir),
                   "screenshot_dir": Path(settings.MEDIA_ROOT) / "tax_fetch" / "_screens",
                   "captcha_mode": tf["CAPTCHA_MODE"], "otp_mode": tf["OTP_MODE"],
                   "navigation": tf.get("NAVIGATION", "fixed"),
                   "portal_kind": tf.get("PORTAL_KIND", "auto")}
        config = AgentConfig(**{**options, **self.config_overrides})
        agent = TaxPortalAgent(config, navigator=self.navigator_factory(),
                               known_names=[self.db(lambda: customer.name)],   # hidden from the LLM
                               on_step=lambda ev: self.db(self._on_step, run, ev),
                               ask_human=lambda kind, prompt, image: self._ask_human(run, kind, prompt, image))
        try:
            with agent:
                agent.login(Credentials(customer.pan, password))
                if agent.portal_name:
                    self.db(services.sync_name_from_portal, customer, agent.portal_name)
                def do_ais():
                    # The newest TAX_FETCH_AIS_YEARS years (or the one asked for); each file is
                    # recorded as it is saved, so a later failure never loses the years fetched.
                    result = agent.fetch_ais_all(
                        run.params.get("fy"),
                        on_saved=lambda saved: self.db(self._record_file, run, customer, saved, None))
                    return {"years": result.years, "files": len(result.files), "new": len(result.new_files),
                            "unchanged": len(result.files) - len(result.new_files), "failed": result.failed}

                def do_returns():
                    # The newest N assessment years (N from the request, else TAX_FETCH_RETURN_YEARS);
                    # each card and file is recorded as it is saved.
                    def saved_return(saved, card):
                        rows = self.db(self._record_returns, run, customer, [card])
                        self.db(self._record_file, run, customer, saved, rows.get(card["ack_no"]))

                    result = agent.fetch_filed_returns(run.params.get("years") or None, on_saved=saved_return)
                    self.db(self._record_returns, run, customer, result.returns)     # cards with no files too
                    s = {"years": result.years, "files": len(result.files), "new": len(result.new_files),
                         "unchanged": len(result.files) - len(result.new_files)}
                    if result.failed:
                        s["failed"] = result.failed
                    return s

                def do_queued():
                    # AIS files the portal queued (too large to download at once), from Activity History.
                    return agent.collect_queued_ais(
                        on_saved=lambda saved: self.db(self._record_file, run, customer, saved, None))

                if run.kind == FetchRun.Kind.AIS:
                    summary = self._with_queued(agent, do_ais(), do_queued)
                elif run.kind == FetchRun.Kind.FILED_RETURNS:
                    summary = do_returns()
                else:
                    # Combined: one login, both fetches, in the same browser session (saves the
                    # second login). Each half is independent — one failing (except a dead
                    # session) does not stop the other, and both results are kept.
                    summary = self._fetch_both(run, agent, do_ais, do_returns, do_queued)
                if agent.portal_name:   # the live portal may only show the name on the AIS tab
                    self.db(services.sync_name_from_portal, customer, agent.portal_name)
                # Navigation telemetry: deterministic by default, so llm_calls should be 0. Any
                # fallback means the fixed route missed an element -- a signal to update a selector.
                summary["nav"] = {"mode": tf.get("NAVIGATION", "fixed"), "llm_calls": agent.llm_steps,
                                  "pii_scrubs": agent._pii_scrubs,
                                  "relocates": agent.llm_relocates, "relocate_hits": agent.llm_relocate_hits,
                                  "deterministic": agent.llm_steps == 0}
                if agent.llm_steps:
                    log.warning("Run %s used the LLM fallback %s time(s): the fixed route missed an "
                                "element -- selector may need updating.", run.pk, agent.llm_steps)
        except AgentStopped as e:
            if e.code in BLOCKING_CODES:
                self.db(services.block_login, customer, f"{e.code}: {e.message}")
            return self._finish(run, FetchRun.Status.STOPPED, error_code=e.code, error_message=e.message,
                                screenshot=e.screenshot, llm_calls=agent.llm_steps)
        except Exception as e:  # noqa: BLE001 - recorded on the run, then the worker carries on
            log.exception("Run %s failed", run.pk)
            return self._finish(run, FetchRun.Status.FAILED, error_code="internal_error",
                                error_message=f"{type(e).__name__}: {e}", llm_calls=agent.llm_steps)
        missed = summary.get("failed") or []
        return self._finish(run, FetchRun.Status.DONE, summary=summary, llm_calls=agent.llm_steps,
                            error_message=("Not fetched: " + "; ".join(missed)) if missed else "")

    # Codes that mean the browser/session is gone: the other half of a combined run can't run
    # either, so the whole run stops. Anything else is section-local and the other half proceeds.
    SESSION_FATAL = {"browser_error", "session_expired", "portal_unreachable", "rate_limited"}

    def _fetch_both(self, run, agent, do_ais, do_returns, do_queued=None):
        """AIS then filed returns in one logged-in session. One half failing (short of a dead
        session) does not stop the other; both results are recorded under this run.

        AIS refusing its handover (ais_access) is tried once more after the filed returns: the
        time they take is the pause before the retry, so the run gets no longer for it. The
        same pause lets the portal prepare any AIS file it queued, fetched last (do_queued)."""
        sections = {}
        for name, fn in (("ais", do_ais), ("filed_returns", do_returns)):
            sections[name] = self._section(agent, name, fn)
        if sections["ais"].get("error") == "ais_access":
            agent._record("open_ais", "ok", "Trying AIS once more now that the filed returns are done")
            sections["ais"] = self._section(agent, "ais", do_ais, retry=True)
        if do_queued is not None:
            sections["ais"] = self._with_queued(agent, sections["ais"], do_queued)
        files = sum(s.get("files", 0) for s in sections.values())
        new = sum(s.get("new", 0) for s in sections.values())
        failed = [f for s in sections.values() for f in (s.get("failed") or [])]
        years = (sections["ais"].get("years") or []) + (sections["filed_returns"].get("years") or [])
        return {"years": years, "files": files, "new": new, "unchanged": files - new,
                "failed": failed, "ais": sections["ais"], "filed_returns": sections["filed_returns"]}

    def _with_queued(self, agent, ais, do_queued):
        """The AIS summary after fetching the files the portal queued (agent.ais_queued) from
        Activity History: those years move from failed to fetched. Anything short of a dead
        session going wrong here leaves them as ais_queued; the run is not failed for it."""
        if not getattr(agent, "ais_queued", None):
            return ais
        try:
            got = do_queued()
        except AgentStopped as e:
            if e.code in self.SESSION_FATAL:
                raise
            agent._record("done", "done", f"Activity History could not be used ({e.code}: {e.message}); "
                                          "the queued AIS years stay not fetched.")
            return ais
        if not got.files:
            return ais
        fetched = {f"FY {y}: ais_queued" for y in got.years}
        ais = dict(ais)
        ais["failed"] = [f for f in ais.get("failed") or [] if f not in fetched]
        ais["years"] = list(ais.get("years") or []) + got.years
        ais["files"] = ais.get("files", 0) + len(got.files)
        ais["new"] = ais.get("new", 0) + len(got.new_files)
        ais["unchanged"] = ais["files"] - ais["new"]
        ais["from_activity_history"] = got.years
        return ais

    def _section(self, agent, name, fn, retry=False):
        """One half of a combined run; a non-fatal stop becomes that half's failure summary."""
        try:
            return fn()
        except AgentStopped as e:
            if e.code in self.SESSION_FATAL:
                raise                        # the session is gone; the other half can't run
            label = "AIS" if name == "ais" else "filed returns"
            if retry:
                then = "on the second try too."
            elif name == "ais" and e.code == "ais_access":
                then = "fetching the filed returns, then trying AIS again."
            else:
                then = "the other fetch still ran."
            agent._record("done", "done", f"{label} could not be fetched ({e.code}: {e.message}); {then}")
            return {"years": [], "files": 0, "new": 0, "unchanged": 0,
                    "failed": [f"{label}: {e.code}"], "error": e.code, **({"retried": True} if retry else {})}

    # ------------------------------------------------------------ DB-thread work

    def _on_step(self, run, event):
        RunStep.objects.create(run=run, step=event["step"], status=event["status"],
                               detail=event["detail"][:2000], seconds=event["seconds"])
        stage = STAGE_FOR_STEP.get(event["step"])
        if stage and run.stage != stage:
            run.stage = stage
            FetchRun.objects.filter(pk=run.pk).update(stage=stage)

    def _record_returns(self, run, customer, cards):
        rows = {}
        for c in cards:
            try:
                filed = date.fromisoformat(c.get("filing_date") or "")
            except ValueError:
                filed = None
            fr, _ = FiledReturn.objects.update_or_create(
                customer=customer, ack_no=c["ack_no"],
                defaults={"pan": customer.pan, "assessment_year": c["assessment_year"], "itr_form": c["itr_form"],
                          "filing_type": c.get("filing_type", ""), "filing_date": filed,
                          "status": c.get("status", ""), "run": run, "last_seen_at": timezone.now()})
            rows[c["ack_no"]] = fr
        return rows

    def _record_file(self, run, customer, saved, filed_return):
        rel = _media_relative(saved.path)
        now = timezone.now()
        # A file already on disk (but new to the database) keeps the date it was first stored.
        first_stored = (datetime.fromtimestamp(Path(saved.path).stat().st_mtime, tz=dt_timezone.utc)
                        if saved.unchanged else now)
        file, created = FetchedFile.objects.get_or_create(
            path=rel,
            defaults={"customer": customer, "run": run, "filed_return": filed_return, "kind": FILE_KIND[saved.kind],
                      "period": saved.period, "portal_filename": saved.portal_filename, "size": saved.size,
                      "sha256": saved.sha256, "downloaded_at": first_stored, "last_confirmed_at": now})
        if not created:
            file.last_confirmed_at = now
            file.run = run
            if filed_return and not file.filed_return_id:
                file.filed_return = filed_return
            file.save(update_fields=["last_confirmed_at", "run", "filed_return"])
        action = AuditEvent.Action.FILE_UNCHANGED if saved.unchanged else AuditEvent.Action.FILE_SAVED
        services.audit(action, run=run, file=file, size=saved.size)
        return file

    def _finish(self, run, status, *, error_code="", error_message="", screenshot=None, summary=None, llm_calls=0):
        def save():
            run.refresh_from_db()
            run.status = status
            if status == FetchRun.Status.DONE:
                run.stage = FetchRun.Stage.DONE
            run.error_code, run.error_message = error_code, error_message[:5000]
            run.screenshot_path = _media_relative(screenshot) if screenshot else ""
            run.summary = summary or {}
            run.llm_calls = llm_calls
            run.finished_at = timezone.now()
            run.save()
            run.human_requests.filter(status=HumanRequest.Status.WAITING).update(status=HumanRequest.Status.EXPIRED)
            if status == FetchRun.Status.DONE:
                type(run.customer).objects.filter(pk=run.customer_id).update(last_fetched_at=run.finished_at)
            services.audit(AuditEvent.Action.RUN_FINISHED, run=run, status=status, error_code=error_code,
                           seconds=run.seconds, llm_calls=llm_calls)
            announce_run_finished(run)      # subscribers' errors are logged, never raised
            return run
        return self.db(save)

    # ----------------------------------------------------------------- needs you

    def _ask_human(self, run, kind, prompt, image):
        """Called by the agent (browser thread). Parks the run in 'Needs you' until answered."""
        def open_request():
            hr = services.open_human_request(run, kind, prompt, image)
            FetchRun.objects.filter(pk=run.pk).update(status=FetchRun.Status.NEEDS_YOU)
            RunStep.objects.create(run=run, step=kind, status="waiting", detail=f"Needs you: {prompt}")
            return hr.pk

        request_id = self.db(open_request)
        try:
            while True:
                answer = self.db(services.take_human_answer, request_id)
                if answer is not None:
                    break
                time.sleep(self.human_poll_seconds)
        except services.ServiceError as e:
            raise AgentStopped(e.code, e.message) from e
        finally:
            self.db(lambda: FetchRun.objects.filter(pk=run.pk, status=FetchRun.Status.NEEDS_YOU)
                    .update(status=FetchRun.Status.RUNNING))
        return answer
