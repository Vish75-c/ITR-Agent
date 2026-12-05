"""Playwright agent for the TaxDesk (mock) portal and the live e-Filing portal.

Fixed steps (login, menus, buttons) are plain Playwright. When the agent lands
on a screen it does not know (a surprise popup, an unfamiliar page), it asks the
navigator (Claude) which visible element to click, using redacted page text.

On the live portal (eportal.incometax.gov.in) login and AIS go through real_portal.py,
the proven route ported from taxdocs-django.

Rules from the plan:
- fresh browser, no saved cookies, for every run;
- wrong password, locked account or rejected OTP: stop, never retry;
- the password goes only into the password box, never to the LLM or a log.
"""

import re
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from . import checks, real_portal, storage
from .checks import (CheckFailed, check_ais_download, check_ais_json, check_ais_pdf, check_return_download, check_return_json,
                     check_return_pdf)
from .captcha_dddd import make_ddddocr_reader
from .config import MACHINE_CAPTCHA_MODES, AgentConfig
from .errors import AgentStopped
from .navigator import CaptchaUnavailable, Element, NavigatorError, make_captcha_reader
from .redact import redact, scan_for_pii

# Pages the fixed script knows, by <body data-page="...">.
STOP_PAGES = {
    "account-locked": ("account_locked", "The portal says the account is locked."),
    "too-many-requests": ("rate_limited", "The portal says we sent too many requests."),
}

# How a page identifies itself. The mock portal sets <body data-page="...">; a real portal
# does not, so we fall back to its URL (hash route for single-page apps, else the path) and
# map well-known fragments onto the same ids the rest of the agent uses.
_PAGE_ID_JS = r"""
(function () {
  var dp = (document.body && document.body.dataset) ? document.body.dataset.page : '';
  if (dp) return dp;
  var raw = (window.location.hash || '').replace(/^#\/?/, '');
  if (!raw) raw = (window.location.pathname || '').replace(/^\/+/, '');
  var h = raw.toLowerCase();
  if (h.indexOf('otp') !== -1) return 'login-otp';
  if (h.indexOf('login') !== -1 || h.indexOf('signin') !== -1) return 'login';
  if (h.indexOf('ais') !== -1 || h.indexOf('annual-information') !== -1) return 'ais';
  if (h.indexOf('filed-return') !== -1 || h.indexOf('view-filed') !== -1
      || h.indexOf('e-filed') !== -1) return 'filed-returns';
  if (h.indexOf('dashboard') !== -1 || h.indexOf('home') !== -1 || h === '') return 'dashboard';
  return h.split(/[\/?#]/)[0] || '';
})()
"""

# Text the real portal shows that means "stop, do not retry" (case-insensitive substring match).
STOP_TEXTS = (
    ("account_locked", ("account is locked", "account has been locked", "account is blocked",
                        "temporarily blocked", "account is temporarily")),
    ("rate_limited", ("too many attempts", "too many requests", "try again later",
                      "exceeded the maximum")),
)

# Moves the agent refuses whatever the LLM says: they cannot be undone on a real tax account.
# Whole words only, so "Taxpayer" or "Download" are fine.
BLOCKED_RE = re.compile(r"\b(log ?out|sign ?out|delete|remove|pay|pay now|e-?pay|make payment|"
                        r"file (income tax|itr|return|revised)|submit|change password|update|"
                        r"e-?verify|revoke|withdraw|deactivate)\b", re.I)

_COLLECT_JS = """
() => {
  const dialog = [...document.querySelectorAll('[role=dialog][aria-modal=true]')]
      .find(d => d.offsetParent !== null || getComputedStyle(d).position === 'fixed');
  const root = dialog || document.body;
  // Everything a person can press or choose. Text boxes are left out: the LLM never types.
  const sel = 'button, a[href], a[role], [role=button], [role=link], [role=menuitem], [role=tab], [role=option], '
            + '[role=checkbox], [role=radio], input[type=submit], input[type=button], input[type=checkbox], '
            + 'input[type=radio], select';
  const seen = [];
  let ref = 0;
  document.querySelectorAll('[data-agent-ref]').forEach(e => e.removeAttribute('data-agent-ref'));
  const labelOf = (el) => {
    if (el.tagName === 'INPUT' && (el.type === 'checkbox' || el.type === 'radio')) {
      const l = (el.id && document.querySelector('label[for="' + el.id + '"]')) || el.closest('label');
      return (l ? l.innerText : '') || el.getAttribute('aria-label') || el.name || '';
    }
    if (el.tagName === 'SELECT') {
      const l = (el.id && document.querySelector('label[for="' + el.id + '"]')) || el.closest('label');
      return (el.getAttribute('aria-label') || (l ? l.innerText : '') || el.name || 'dropdown')
             + ' (now: ' + (el.options[el.selectedIndex]?.text || '') + ')';
    }
    return el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('title') || '';
  };
  for (const el of root.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    if (r.width === 0 || r.height === 0 || style.visibility === 'hidden' || style.display === 'none') continue;
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') continue;
    if (el.closest('[data-agent-ref]')) continue;            // a button inside a link already listed
    const text = labelOf(el).trim().replace(/\\s+/g, ' ');
    if (!text) continue;
    ref += 1;
    el.setAttribute('data-agent-ref', String(ref));
    const role = el.getAttribute('role')
        || (el.tagName === 'INPUT' ? el.type : el.tagName.toLowerCase());
    seen.push({ref, role, text: text.slice(0, 100),
               opensMenu: el.getAttribute('aria-haspopup') === 'true',
               menuOpen: el.getAttribute('aria-expanded') === 'true',
               options: el.tagName === 'SELECT' ? [...el.options].map(o => o.text.trim()).slice(0, 40) : []});
    if (seen.length >= 150) break;
  }
  return {inDialog: !!dialog, text: root.innerText.slice(0, 6000), elements: seen};
}
"""


@dataclass
class SavedFile:
    kind: str
    pan: str
    period: str            # "FY2025-26" or "AY2026-27"
    path: str
    size: int
    sha256: str
    portal_filename: str
    seconds: float
    unchanged: bool = False          # True: identical to a version already saved, nothing written
    details: dict = field(default_factory=dict)
    companions: list = field(default_factory=list)   # the same year's other files (the AIS PDF)
    notes: list = field(default_factory=list)        # "FY 2025-26 PDF: download_missing"


@dataclass
class FiledReturnsResult:
    returns: list                    # one dict per card on View Filed Returns, newest first
    files: list                      # SavedFile for every document fetched
    years: list                      # assessment years that were fetched
    failed: list = field(default_factory=list)   # "AY 2023-24 Download JSON: download_missing"

    @property
    def new_files(self):
        return [f for f in self.files if not f.unchanged]


@dataclass
class AisResult:
    files: list                      # SavedFile per financial year fetched
    years: list                      # "2025-26", ... newest first
    failed: list                     # "FY 2023-24: download_missing", or a note on years not reached

    @property
    def new_files(self):
        return [f for f in self.files if not f.unchanged]


# Stops that lose only the one AIS year being fetched; the next year is still tried.
# Anything else (login gone, lockout, rate limit, nobody answering "Needs you") ends the run.
YEAR_ONLY_STOPS = {"download_missing", "file_check_failed", "captcha_rejected", "fy_not_available",
                   "ais_requested", "timeout", "ais_pdf_too_large", "download_refused", "ais_queued"}


# AIS PDF failures that switch the year to the JSON (AIS Utility file), with how they are reported.
AIS_PDF_FALLBACK_CODES = {
    "ais_pdf_too_large": "too large",
    "download_refused": "refused by the portal",
    "download_missing": "download did not start",
    "file_check_failed": "file failed its check",
    "timeout": "timed out",
    # The format menu's PDF choice started nothing within OPTIONS_GIVE_UP_S (run #133 waited
    # 3 min twice): go to the JSON now instead of reopening AIS and trying the PDF again.
    "ais_format_menu": "did not start from the format menu",
}

RETURN_DOCS = (("form", "Download Form"), ("receipt", "Download Receipt"), ("json", "Download JSON"))


class TaxPortalAgent:
    """Use as a context manager:

        with TaxPortalAgent(config, navigator=ClaudeNavigator()) as agent:
            agent.login(credentials)
            agent.open_ais()
    """

    def __init__(self, config=None, navigator=None, on_step=None, ask_human=None, known_names=()):
        self.config = config or AgentConfig()
        self.navigator = navigator
        self.on_step = on_step or (lambda event: None)
        self.ask_human = ask_human
        self.steps = []
        self.llm_steps = 0
        self._pii_scrubs = 0          # times the PII guard had to re-redact before the LLM
        self._ais_year_in_progress = None   # the AIS year being fetched (for the format-menu retry)
        self.ais_queued = {}   # FY -> Reference ID: AIS files the portal queued (see collect_queued_ais)
        self.llm_relocates = 0        # Tier 2 single-shot "which control is it?" calls
        self.llm_relocate_hits = 0    # ... that reached the goal with that one move
        self.portal_name = None
        self._fallback_noted = False
        self._sensitive = []
        # Names to hide from the LLM: the customer's stored name, plus whatever the portal
        # shows or sends (read after login). The PAN is added at login.
        self._known_names = [n for n in known_names if n]
        self._names = real_portal.NameCollector()
        self._llm_switch_to = None   # a tab the LLM asked to work in (switch_tab)
        self.last_llm_action = None
        self._captcha_reader = None          # built lazily, only in "ddddocr" / "auto" CAPTCHA mode
        self._captcha_answers = 0            # answers given for the current download's CAPTCHA
        self._captcha_reader_built = False
        self._downloads = []
        self._pw = self._browser = self._context = self.page = None
        self._sb = None          # SeleniumBase stealth driver, only in stealth mode
        self._ais_tab = None     # live portal: AIS opens in its own tab (ais.insight.gov.in)
        self._fy_picker = None   # live portal: the AIS year selector, once found

    # ------------------------------------------------------------------ lifecycle

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def start(self):
        with self._step("start", "Open a fresh browser"):
            if self.config.use_stealth():
                # Attach to a SeleniumBase stealth Chrome over CDP. SeleniumBase launches a
                # fresh browser with a throwaway profile, so the "no saved cookies" rule holds.
                self._start_stealth()
            elif self.config.use_real_chrome():
                # Remote portal: the installed Chrome with the automation flags removed (the
                # setup that logs in to the live e-Filing portal). New context = no cookies.
                self._pw = sync_playwright().start()
                self._browser = real_portal.launch(self._pw, headless=self.config.headless,
                                                   extra_args=self.config.browser_launch_args(),
                                                   log=lambda m: self._record("start", "ok", m))
                self._context = real_portal.new_context(self._browser)
                self._context.on("response", self._names.on_response)
                self.page = self._context.new_page()
            else:
                self._pw = sync_playwright().start()
                self._browser = self._pw.chromium.launch(headless=self.config.headless,
                                                         args=self.config.browser_launch_args())
                # New context = no cookies or storage from earlier runs.
                self._context = self._browser.new_context(accept_downloads=True)
                self.page = self._context.new_page()
            self._context.set_default_timeout(self.config.timeout_ms)
            # Playwright needs a real function as the handler (it sets attributes on it).
            self.page.on("download", lambda d: self._downloads.append(d))

    def _start_stealth(self):
        # Imported lazily so the normal (and test) path never needs seleniumbase installed.
        from seleniumbase import sb_cdp

        kwargs = {"headless": self.config.headless}
        if self.config.stealth_use_chromium:
            kwargs["use_chromium"] = True
        if self.config.proxy:
            kwargs["proxy"] = self.config.proxy
        # Launch the stealth browser BEFORE starting Playwright's sync loop: SeleniumBase
        # drives its own asyncio loop, and Playwright's sync API will not let it run once
        # started. get_endpoint_url() also applies nest-asyncio so the two can then coexist.
        self._sb = sb_cdp.Chrome(**kwargs)
        # With an authenticated proxy the first navigation must go through the stealth
        # driver before Playwright attaches, so proxy auth and fingerprint take effect;
        # _goto() keeps routing through it afterwards.
        if self.config.proxy:
            try:
                self._sb.goto(self.config.portal_url)
            except Exception:
                pass
        endpoint = self._sb.get_endpoint_url()
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.connect_over_cdp(endpoint)
        # connect_over_cdp exposes the already-open default context and its page.
        self._context = self._browser.contexts[0]
        pages = self._context.pages
        self.page = pages[0] if pages else self._context.new_page()

    def close(self):
        if self._sb is not None:
            # Disconnect Playwright first, then let SeleniumBase close the real Chrome.
            try:
                if self._browser:
                    self._browser.close()
            except PlaywrightError:
                pass
            try:
                self._sb.quit()
            except Exception:
                pass
        else:
            for thing in (self._context, self._browser):
                try:
                    if thing:
                        thing.close()
                except PlaywrightError:
                    pass
        if self._pw:
            self._pw.stop()
        self._pw = self._browser = self._context = self.page = self._sb = None

    def _goto(self, url):
        """Open a URL. In stealth mode go through the SeleniumBase driver (stealthier, and
        required for an authenticated proxy); otherwise drive the Playwright page directly."""
        if self._sb is not None:
            self._sb.goto(url)
        else:
            self.page.goto(url)

    def _on_bot_challenge(self):
        """True if the page is a Cloudflare / reCAPTCHA / hCaptcha-style human check, False
        if not, None if this SeleniumBase build does not expose the detectors."""
        try:
            src = self._sb.get_page_source()
            return bool(self._sb._on_a_cf_turnstile_page(src)
                        or self._sb._on_a_g_recaptcha_page(src)
                        or self._sb._on_an_incapsula_hcaptcha_page()
                        or self._sb._on_a_friendly_captcha_page())
        except Exception:
            return None

    def _clear_bot_challenge(self):
        """Best-effort: in stealth mode, click through a Cloudflare/reCAPTCHA-style browser
        check if the portal shows one. This does NOT read a text/image CAPTCHA — that still
        goes to a person (real_portal.await_download). No-op when stealth is off."""
        if self._sb is None:
            return
        if self._on_bot_challenge() is False:     # None (unknown) still tries, just in case
            return
        with self._step("bot-check", "Clear the browser-check challenge"):
            try:
                self._sb.solve_captcha()          # safe no-op if no challenge is present
                self.page.wait_for_load_state("networkidle")
            except Exception:
                pass

    # ---------------------------------------------------------------------- steps

    def login(self, credentials):
        self._sensitive = [credentials.pan, *self._known_names]
        # The password is never on screen as text, but the LLM guard checks for it anyway
        # (exact match only: it is not a name, so its parts are not hunted for separately).
        self._password = credentials.password or ""
        page = self.page
        with self._step("login", f"Log in at {self.config.portal_url}"):
            if self.config.is_efiling_portal():
                return self._login_real(credentials)
            # The bundled mock portal serves its form at <origin>/login; any other portal_url
            # is already the login page and is opened as given.
            if self.config.portal_kind != "real" and self.config._is_local_portal():
                target = self._url("/login")
            else:
                target = self.config.portal_url
            try:
                self._goto(target)
            except Exception as e:
                raise self._stop("portal_unreachable",
                                 f"Could not open {target}: {str(e).splitlines()[0]}") from e
            page.wait_for_load_state("networkidle")
            # A real portal may gate the login page behind a Cloudflare/reCAPTCHA-style
            # "are you human" check; in stealth mode SeleniumBase can click through it.
            self._clear_bot_challenge()
            if self._is_mock():
                self._login_mock(credentials)
            else:
                self._login_real(credentials)

    def _login_mock(self, credentials):
        page = self.page
        self._wait_for_page("login-pan")
        self._pause()
        page.fill("#pan", credentials.pan)
        page.click("#pan-continue")
        self._wait_until("p === 'login-password' || !!document.querySelector('#login-error')")
        if self._page_id() != "login-password":
            raise self._stop("unknown_pan", self._error_text())

        self._pause()
        page.check("#secure-message-confirm")
        page.fill("#password", credentials.password)
        page.click("#login-button")
        self._wait_until("p !== 'login-password' || !!document.querySelector('#login-error')")
        pid = self._page_id()
        if pid == "login-password":
            # Never retry: a second wrong guess brings the account closer to lockout.
            raise self._stop("wrong_password", self._error_text())
        self._raise_if_stop_page(pid)

        if pid == "login-otp":
            self._enter_otp()
            pid = self._page_id()

        if pid != "dashboard":
            self._wait_for_page("dashboard")
        name = (page.text_content("#header-user-name") or "").strip()
        self.portal_name = name            # the taxpayer's name as the portal shows it
        self._sensitive.append(name)

    def _login_real(self, credentials):
        """Log in to the live e-Filing portal with the taxdocs-django route (real_portal.login).

        The password is typed straight into the password box and never leaves the browser.
        A wrong password, unknown PAN, locked account or rejected OTP stops the run; it is
        never retried. Only the portal's "Request is not authenticated" session glitch is
        re-submitted (config.auth_retries times), as a person would press Continue again."""
        # The e-Filing portal must be entered at its login SPA route; a customer may have been
        # saved with the public home page (www.incometax.gov.in/...) or another e-Filing URL,
        # which has no PAN box. Always start at the canonical login page for income-tax.gov.in.
        login_url = real_portal.LOGIN_URL if self.config.is_efiling_portal() else self.config.portal_url
        self._portal_call("login", real_portal.login, self.page, credentials.pan, credentials.password,
                          login_url=login_url, ask_otp=self._ask_otp,
                          auth_attempts=1 + max(0, self.config.auth_retries), assist=self._llm_assist)
        self.portal_name = real_portal.read_user_name(self.page)
        if self.portal_name:
            self._sensitive.append(self.portal_name)

    def _learn_names(self, page):
        """Before anything goes to the LLM: add the taxpayer's name from every source we have
        (the portal's data, its page header) to the redaction list."""
        found = list(self._names.names())
        try:
            shown = real_portal.read_user_name(page) if not self._is_mock() else ""
        except PlaywrightError:
            shown = ""
        if shown:
            found.append(shown)
            if not self.portal_name:
                self.portal_name = shown
        for n in found:
            if n and n not in self._sensitive:
                self._sensitive.append(n)

    def _ask_otp(self):
        """Live portal OTP: from a person in the 'Needs you' inbox. Without one (a CLI run in a
        visible browser) return None and the person types it into the Chrome window."""
        if not self.ask_human:
            return None
        self._record("otp", "ok", "The portal asked for an OTP")
        return self.ask_human("otp", "Enter the OTP the income-tax portal sent to the taxpayer", None)

    def _get_captcha_reader(self):
        """The machine CAPTCHA reader, built once: ddddocr in 'ddddocr' mode, the Claude Code CLI
        in 'auto' mode. None in other modes, or if the tool is not installed; the caller then
        falls back to a person."""
        if not self._captcha_reader_built:
            self._captcha_reader_built = True
            mode = self.config.effective_captcha_mode()
            if mode == "ddddocr":
                self._captcha_reader = make_ddddocr_reader()
            elif mode == "auto":
                self._captcha_reader = make_captcha_reader("auto", model=self.config.captcha_model)
        return self._captcha_reader

    def _reader_name(self):
        return getattr(self._captcha_reader, "name", "Claude Code")

    def _auto_captcha(self):
        """True if CAPTCHAs should be read by a machine ('ddddocr' / 'auto' mode, reader installed)."""
        return (self.config.effective_captcha_mode() in MACHINE_CAPTCHA_MODES
                and self._get_captcha_reader() is not None)

    def _human_fallback(self):
        """True if a CAPTCHA may go to a person: only in human mode. In ddddocr / auto mode the
        download is given up when the reader cannot get the CAPTCHA through ('Needs you' is
        never used for CAPTCHAs there)."""
        return (self.ask_human is not None
                and self.config.effective_captcha_mode() not in MACHINE_CAPTCHA_MODES)

    def _give_up_captcha(self, why):
        """No person fallback: lose only this download (captcha_rejected is a year-only stop)."""
        return self._stop("captcha_rejected", f"{why}; this download is given up.")

    def _machine_captcha_tries(self):
        """Answers the machine reader may submit for one CAPTCHA before a person takes over."""
        if not self._auto_captcha():
            return 0
        return max(1, self.config.captcha_machine_tries)

    def _captcha_tries(self):
        """Total CAPTCHA answers allowed for one download: the reader's, then a person's."""
        tries = self._machine_captcha_tries() + (self.config.max_human_captcha_tries if self._human_fallback() else 0)
        return max(1, tries)          # 1: let _ask_captcha say why nobody can answer

    def _captcha_callback(self):
        """ask_captcha for real_portal downloads (None when nobody can answer), starting a fresh
        count of answers for this download."""
        self._captcha_answers = 0
        if self.config.effective_captcha_mode() in MACHINE_CAPTCHA_MODES and not self._human_fallback():
            return self._ask_captcha              # gives up itself when the reader cannot help
        return self._ask_captcha if (self.ask_human or self._auto_captcha()) else None

    def _ask_captcha(self, image):
        """Live portal CAPTCHA. In 'ddddocr' / 'auto' mode the reader (ddddocr / Claude Code CLI)
        reads the image and the agent types it, for up to _machine_captcha_tries() answers;
        after that (or if the reader cannot read it) it goes to a person in the 'Needs you' inbox."""
        self._captcha_answers += 1
        if self._auto_captcha() and self._captcha_answers <= self._machine_captcha_tries():
            reader, name = self._get_captcha_reader(), self._reader_name()
            try:
                answer = reader.read(image)
            except CaptchaUnavailable as e:
                if not self._human_fallback():
                    raise self._give_up_captcha(f"{name} could not read the CAPTCHA ({e})")
                self._record("captcha", "ok", f"{name} could not read the CAPTCHA ({e}); asking a person")
            else:
                if answer:
                    self._record("captcha", "ok", f"The portal asked for a CAPTCHA; {name} read it"
                                 + (f" (try {self._captcha_answers})" if self._captcha_answers > 1 else ""))
                    return answer
                if not self._human_fallback():
                    raise self._give_up_captcha(f"{name} could not make out the CAPTCHA")
                self._record("captcha", "ok", f"{name} could not make out the CAPTCHA; asking a person")
        elif self._auto_captcha() and self._captcha_answers == self._machine_captcha_tries() + 1:
            self._record("captcha", "ok", f"{self._reader_name()} did not get the CAPTCHA through; asking a person")
        if not self._human_fallback():
            if self.config.effective_captcha_mode() in MACHINE_CAPTCHA_MODES and not self._auto_captcha():
                raise self._give_up_captcha("No CAPTCHA reader is installed (run ./start.sh to set up ddddocr)")
            if self.ask_human is None:
                return None
            raise self._give_up_captcha(f"{self._reader_name()} did not get the CAPTCHA through in "
                                        f"{self._machine_captcha_tries()} tries")
        self._record("captcha", "ok", "The portal asked for a CAPTCHA")
        return self.ask_human("captcha", "Type the characters in the CAPTCHA image", image)

    # Codes from _llm_step that mean "Claude could not help": the fixed step's own error is
    # reported instead. Anything else (a blocked click, the session gone) stops as usual.
    _ASSIST_GAVE_UP = ("llm_unsure", "llm_error", "too_many_llm_steps", "screen_changed", "element_missing")

    def _llm_assist(self, page, goal, done, max_moves=4):
        """Live portal fallback: a fixed step could not find its element (the portal changed).

        Claude picks clicks on `page` toward `goal`, from redacted text and the on-screen
        buttons, as in _llm_step; after every move code checks `done()`. Returns True when
        done, False when Claude is unavailable or gives up (the caller then stops the run).
        Never used while a CAPTCHA box is on screen, and never types anything."""
        if self.navigator is None:
            self._record("llm", "skipped", f"No LLM available to help with: {goal}")
            return False
        self._record("llm", "ok", f"The fixed route did not match the page; asking the LLM to: {goal}")
        history = []
        if done():
            return True
        if self._llm_relocate(page, goal, done):                 # Tier 2: one narrow question
            return True
        if self.llm_relocates:                                   # Tier 3: the open decision loop
            history.append("A single direct attempt to find the control did not reach the goal.")
        for _ in range(max_moves):
            if done():
                return True
            if real_portal.first_visible(page, real_portal.CAPTCHA_INPUTS) is not None:
                return bool(done())          # a CAPTCHA is for a person, never the LLM
            try:
                history.append(self._llm_step(goal, history, page=page))
            except AgentStopped as e:
                if e.code not in self._ASSIST_GAVE_UP:
                    raise
                self._record("llm", "stopped", f"LLM could not help: {e.message}")
                return False
            if self._llm_switch_to is not None:          # the LLM moved to another tab
                page, self._llm_switch_to = self._llm_switch_to, None
            if self.last_llm_action == "done" and not done():
                history.append("The agent checked: the goal is NOT reached yet on this screen.")
        return bool(done())

    def _llm_relocate(self, page, goal, done):
        """Tier 2: the fixed selector missed, so ask the LLM ONE narrow question -- which control
        on screen is `goal`? -- and do that single click / hover / select. True when `done()`
        afterwards. False (go on to the Tier 3 loop) when the navigator has no `locate`, is
        unsure, picks something refused, or the move did not reach the goal. Same redaction,
        PII guard, blocked-action check and step budget as _llm_step."""
        locate = getattr(self.navigator, "locate", None)
        if locate is None or self.llm_steps >= self.config.max_llm_steps:
            return False
        if real_portal.first_visible(page, real_portal.CAPTCHA_INPUTS) is not None:
            return False                         # a CAPTCHA is for a person, never the LLM
        self.llm_steps += 1
        self.llm_relocates += 1
        self.last_llm_action = None
        real_portal._settle(page, 15000, 500)
        elements, page_text = self._collect(page)
        page_text, elements, _, _ = self._guard_llm_payload(goal, page_text, elements, [], [])
        try:
            decision = locate(goal, page_text, elements)
        except NavigatorError as e:
            self._record("llm", "ok", f"LLM relocate failed ({e}); trying step by step")
            return False
        self.last_llm_action = decision.action
        if decision.action not in ("click", "hover", "select"):
            self._record("llm", "ok", f"LLM could not point at the control directly ({decision.reason}); "
                                      "trying step by step")
            return False
        try:
            self._llm_do(page, page, decision, elements, self._where(page, page))
        except AgentStopped as e:
            if e.code not in self._ASSIST_GAVE_UP:
                raise
            self._record("llm", "ok", f"LLM relocate did not work ({e.message}); trying step by step")
            return False
        if done():
            self.llm_relocate_hits += 1
            self._record("llm", "ok", "LLM found the moved control in one step")
            return True
        return False

    def _portal_call(self, step, fn, *args, **kwargs):
        """Run a real_portal function: its log lines become (redacted) run steps and a
        PortalStop becomes AgentStopped with a screenshot."""
        log = lambda msg: self._record(step, "ok", redact(str(msg), self._sensitive)[:2000])
        try:
            return fn(*args, log=log, **kwargs)
        except real_portal.PortalStop as e:
            raise self._stop(e.code, e.message) from e

    def open_ais(self):
        """From wherever we are after login, get to the AIS page."""
        if not self._is_mock():
            return self._open_ais_real()
        with self._step("open_ais", "Open Annual Information Statement"):
            self._navigate("ais", goal="Reach the Annual Information Statement (AIS) page.",
                           known={"dashboard": "#nav-ais"})

    def _reopen_ais_real(self):
        """Close the AIS tab and open AIS again from the e-Filing menu (a new tab)."""
        old, self._ais_tab = self._ais_tab, None
        if old is not None and not old.is_closed():
            try:
                old.close()
            except PlaywrightError:
                pass
        return self._open_ais_real()

    def _open_ais_real(self):
        """Live portal: e-Filing menu -> AIS, which opens ais.insight.gov.in in a new tab."""
        if self._ais_tab is not None and not self._ais_tab.is_closed():
            return self._ais_tab
        with self._step("open_ais", "Open AIS (opens ais.insight.gov.in in a new tab)"):
            self._ais_tab = self._portal_call("open_ais", real_portal.open_ais_portal, self._context, self.page,
                                              assist=self._llm_assist)
            if not self.portal_name:     # the AIS header shows "<NAME> <PAN>"
                self.portal_name = real_portal.read_user_name(self._ais_tab)
                if self.portal_name:
                    self._sensitive.append(self.portal_name)
        return self._ais_tab

    def _fetch_ais_real(self, fy=None):
        """Live portal AIS for one year, with one retry when the portal shows its format menu
        instead of the download dialog and the menu starts no download (run #117: the same
        year got the normal dialog on the next run). The retry opens AIS again from the
        e-Filing menu in a fresh tab; a second failure loses only this year (download_missing)."""
        self._ais_year_in_progress = fy
        try:
            return self._fetch_ais_real_once(fy)
        except AgentStopped as e:
            if e.code != "ais_format_menu":
                raise
            year = self._ais_year_in_progress or fy
            self._record("download", "ok", f"FY {year or '?'}: the portal's format menu started no download; "
                                           "opening AIS again and trying this year once more")
        self._reopen_ais_real()
        try:
            return self._fetch_ais_real_once(year)
        except AgentStopped as e:
            if e.code != "ais_format_menu":
                raise
            raise self._stop("download_missing", f"Tried twice: {e.message}") from e

    def _fetch_ais_real_once(self, fy=None):
        """Live portal AIS: pick the year (when asked), Download AIS/TIS -> AIS JSON, store.

        The portal's AIS JSON is encrypted (it opens in the AIS Utility), so the check only
        confirms it is a non-empty file; the year comes from the page ("F.Y. 2026-27")."""
        t0 = time.monotonic()
        pan = self._sensitive[0]
        tab = self._open_ais_real()
        page_log = lambda msg: self._record("select_fy", "ok", redact(str(msg), self._sensitive))

        with self._step("select_fy", "Pick the financial year"):
            real_portal.close_dialog(tab)
            # The year dropdown lives on the 'AIS' sub-tab; Instructions shows only one year.
            real_portal.open_ais_statement(tab, page_log)
            shown = real_portal.current_fy(tab)
            if not shown and not fy:
                # Some accounts' Instructions page shows no year and no download: use the AIS tab.
                real_portal.show_ais_tab(tab, page_log)
                shown = real_portal.current_fy(tab)
            if not shown and not fy and self._llm_assist(
                    tab, "Make the page show the Annual Information Statement (AIS) for a financial year: "
                         "open the 'AIS' tab next to 'Instructions' and, if a year must be chosen, choose the "
                         "latest one. Done when the page shows 'F.Y. <year>'. Do not download anything.",
                    lambda: real_portal.current_fy(tab) is not None):
                shown = real_portal.current_fy(tab)
            if fy and shown != fy:
                picker = self._fy_picker or real_portal.find_fy_picker(tab)
                if not picker:
                    raise self._stop("fy_not_available", f"FY {fy} was asked for, but the AIS page shows "
                                     f"FY {shown or '?'} and has no year selector the agent can find.")
                if fy not in picker["years"]:
                    raise self._stop("fy_not_available",
                                     f"FY {fy} is not offered; the portal has {picker['years']}.")
                if not real_portal.select_fy(tab, picker, fy, page_log):
                    # The previous year's download popup can stay over the page and block the
                    # dropdown. (A reload does not help: the AIS site then drops back to e-Filing.)
                    # Open AIS again from the e-Filing menu in a fresh tab -- the route that
                    # worked for the first year -- and switch the year there, once.
                    page_log(f"  switching to FY {fy} failed; opening AIS again from the e-Filing menu")
                    tab = self._reopen_ais_real()
                    real_portal.open_ais_statement(tab, page_log)
                    if not real_portal.select_fy(tab, picker, fy, page_log):
                        page_log("Details for fixing this:\n" + real_portal.fy_diagnostics(tab)
                                 + "\n" + real_portal.nav_diagnostics(tab))
                        raise self._stop("fy_not_available", f"Could not switch the AIS page to FY {fy}.")
                shown = real_portal.current_fy(tab) or fy
            fy = shown or fy
            self._ais_year_in_progress = fy
            if not fy:
                page_log("Details for fixing this:\n" + real_portal.fy_diagnostics(tab))
                raise self._stop("fy_not_available", "Could not tell which financial year the AIS page shows "
                                 "(no 'F.Y.' on the Instructions page or the AIS tab).")
            self._record("select_fy", "ok", f"AIS page shows FY {fy}")

        def fetch_doc(doc, started):
            fmt = doc.upper()
            with self._step("download", f"Download AIS ({fmt}) for FY {fy}"):
                download = self._portal_call(
                    "download", real_portal.download_ais, tab, fmt, fy=fy,
                    ask_captcha=self._captcha_callback(), captcha_tries=self._captcha_tries(),
                    assist=self._llm_assist)
            with self._step("check", "Check the AIS file" if doc == "json" else f"Check the AIS {fmt}"):
                if doc == "json":
                    saved = self._store_ais_json(download, fy, started)
                else:
                    saved, data = self._check_and_store(
                        download, kind="ais_pdf", period=f"FY{fy}",
                        check=lambda f: check_ais_pdf(f, pan),
                        final_path=storage.ais_path(self.config.media_dir, pan, fy, ext="pdf"),
                        family_glob="AIS_*.pdf", t0=started)
                    saved.details = {"encrypted": bool(data.get("encrypted")), "pages": data.get("pages")}
            return saved

        saved = self._fetch_ais_docs(fetch_doc, fy, t0, reset=lambda: real_portal.close_dialog(tab))
        real_portal.close_dialog(tab)
        return saved

    def _store_ais_json(self, download, fy, started):
        """Check and store a live-portal AIS JSON (AIS Utility file) for FY `fy`."""
        pan = self._sensitive[0]
        saved, data = self._check_and_store(
            download, kind="ais", period=f"FY{fy}",
            check=lambda f: check_ais_download(f, pan, fy),
            final_path=storage.ais_path(self.config.media_dir, pan, fy),
            family_glob="AIS_*.json", t0=started)
        saved.details = {"assessment_year": data.get("assessment_year"), "totals": data.get("totals"),
                         "encrypted": bool(data.get("encrypted"))}
        return saved

    def collect_queued_ais(self, on_saved=None):
        """Download the AIS files the portal queued in this run (ais_queued: too large to download
        at once) from Activity History on the AIS site. Called after the filed returns, so the
        portal has had a minute or so to prepare them. A year still not ready stays ais_queued.

        Returns an AisResult: the years fetched now, and failed = those still queued."""
        result = AisResult(files=[], years=[], failed=[])
        if not self.ais_queued or self._is_mock():
            return result
        tab = self._open_ais_real()
        with self._step("activity_history", "Fetch the queued AIS files from Activity History"):
            self._portal_call("activity_history", real_portal.open_activity_history, tab, assist=self._llm_assist)
        for fy, ref in list(self.ais_queued.items()):
            started = time.monotonic()
            try:
                with self._step("download", f"Download the queued AIS (JSON) for FY {fy} from Activity History"):
                    download = self._portal_call(
                        "download", real_portal.download_from_activity_history, tab, ref=ref, fy=fy,
                        ask_captcha=self._captcha_callback(), captcha_tries=self._captcha_tries())
                with self._step("check", "Check the AIS file"):
                    saved = self._store_ais_json(download, fy, started)
            except AgentStopped as e:
                if e.code not in YEAR_ONLY_STOPS:
                    raise
                result.failed.append(f"FY {fy}: {e.code}")
                continue
            del self.ais_queued[fy]
            saved.notes.append(f"FY {fy}: AIS JSON was queued by the portal; fetched from Activity History")
            result.years.append(fy)
            result.files.append(saved)
            if on_saved:
                on_saved(saved)
        self._record("done", "done", f"Activity History: {len(result.years)} queued AIS file(s) fetched"
                     + (f"; still being prepared: {', '.join(result.failed)}" if result.failed else ""))
        return result

    def _fetch_ais_docs(self, fetch_doc, fy, t0, reset=None):
        """Each AIS file of config.ais_docs for one year (the download dialog offers them side by
        side). The first is the year's main file: it fails the year. A later one (the PDF after
        the JSON) failing on its own is noted on the main file and the run carries on.

        If the primary is the PDF and it is not fetched (refused as too large or otherwise, no
        download, a file that fails its check, a timeout), fall back to the JSON (AIS Utility
        file) for this year when ais_json_if_pdf_too_large is set."""
        docs = self.config.ais_docs or ("pdf",)
        try:
            main = fetch_doc(docs[0], t0)
        except AgentStopped as e:
            if not (docs[0] == "pdf" and e.code in AIS_PDF_FALLBACK_CODES
                    and self.config.ais_json_if_pdf_too_large and "json" not in docs):
                raise
            why = AIS_PDF_FALLBACK_CODES[e.code]
            self._record("download", "ok",
                         f"The AIS PDF for FY {fy} was not fetched ({why}); "
                         "fetching the JSON (AIS Utility file) instead.")
            if reset:
                reset()                               # clear the stale dialog/message
            main = fetch_doc("json", time.monotonic())
            main.notes.append(f"FY {fy}: AIS PDF {why}; fetched the JSON (AIS Utility file) instead")
            docs = ("json",)                          # no PDF companion to add after a JSON fallback
        for doc in docs[1:]:
            try:
                main.companions.append(fetch_doc(doc, time.monotonic()))
            except AgentStopped as e:
                if e.code not in YEAR_ONLY_STOPS:
                    raise
                main.notes.append(f"FY {fy} {doc.upper()}: {e.code}")
                self._record("download", "ok", f"The AIS {doc.upper()} for FY {fy} was not fetched ({e.code}); "
                                               f"the {docs[0].upper()} is saved.")
        return main

    def fetch_ais_all(self, fy=None, on_saved=None):
        """AIS for the newest config.ais_years financial years the portal offers (0 = every
        year; newest first), or only `fy`.

        on_saved(SavedFile) is called as each year is stored, so a later failure never loses
        it. A year that fails on its own (no file, CAPTCHA rejected, ...) is listed in
        result.failed and the next year is tried; a run-ending stop is raised as usual."""
        years = [fy] if fy else self._ais_years()
        if not fy and years and self.config.ais_years:
            years = years[:self.config.ais_years]
        result = AisResult(files=[], years=[], failed=[])
        if years is None:                      # live portal: no year selector found
            years = [None]
            result.failed.append("other years: the AIS page has no year selector the agent can find")
        self._record("select_fy", "ok", "AIS years to fetch: "
                     + (", ".join(f"FY {y}" for y in years if y) or "the year the page shows"))
        last_stop = None
        for y in years:
            try:
                saved = self.fetch_ais(y)
            except AgentStopped as e:
                if e.code not in YEAR_ONLY_STOPS:
                    raise
                last_stop = e
                year = y or self._ais_year_in_progress
                if e.code == "ais_queued" and year:      # picked up later from Activity History
                    ref = re.search(r"Reference ID (\d+)", e.message or "")
                    self.ais_queued[year] = ref.group(1) if ref else None
                result.failed.append(f"FY {year or '?'}: {e.code}")
                continue
            result.years.append(saved.period[2:])
            result.failed.extend(saved.notes)
            for one in (saved, *saved.companions):
                result.files.append(one)
                if on_saved:
                    on_saved(one)
        if not result.files and last_stop is not None:
            raise last_stop
        n_files = len(result.files)
        self._record("done", "done", f"AIS: {len(result.years)} years"
                     + (f", {n_files} files" if n_files != len(result.years) else "")
                     + f" ({len(result.new_files)} new, {n_files - len(result.new_files)} unchanged)"
                     + (f"; not fetched: {', '.join(result.failed)}" if result.failed else ""))
        return result

    def _ais_years(self):
        """Financial years on offer, newest first; None if the live page has no year selector."""
        if self._is_mock():
            if self._page_id() != "ais" or self._has_dialog():
                self.open_ais()
            self.page.wait_for_selector("#ais-fy-select")
            options = self.page.eval_on_selector_all("#ais-fy-select option", "os => os.map(o => o.value)")
            return sorted({o for o in options if o}, key=lambda y: y[:4], reverse=True)
        tab = self._open_ais_real()
        with self._step("select_fy", "Find the AIS financial years"):
            log = lambda m: self._record("select_fy", "ok", redact(str(m), self._sensitive)[:2000])
            real_portal.close_dialog(tab)
            # The year dropdown is on the 'AIS' sub-tab (the statement view), not the
            # 'Instructions' landing page, which only offers the current year.
            real_portal.open_ais_statement(tab, log)
            picker = real_portal.find_fy_picker(tab)
            if picker is None and real_portal.show_ais_tab(tab, log):
                picker = real_portal.find_fy_picker(tab)
            if picker is None and self._llm_assist(
                    tab, "Show the control for choosing the financial year (F.Y.) of the Annual Information "
                         "Statement: a year dropdown or year buttons. It is usually on the 'AIS' tab next to "
                         "'Instructions'. Do not download anything.",
                    lambda: real_portal.fy_controls_present(tab)):
                picker = real_portal.find_fy_picker(tab)
            if picker is None:
                log("No financial-year selector found; fetching the year the page shows. "
                    "Details for fixing this:\n" + real_portal.fy_diagnostics(tab)
                    + "\n" + real_portal.nav_diagnostics(tab))
                shot = self._screenshot("ais-no-fy-selector")
                if shot:
                    log(f"Full-page screenshot of the AIS page saved to {shot} "
                        "(shows where other years are selected).")
                return None
            self._fy_picker = picker
            log(f"Found {len(picker['years'])} financial years ({picker['kind']}): {', '.join(picker['years'])}")
            return picker["years"]

    def fetch_ais(self, fy=None):
        """On the AIS page: pick the year, Download -> JSON, CAPTCHA, check and save the file.

        `fy` like "2025-26"; None means the latest year the portal offers.
        """
        if not self._is_mock():
            return self._fetch_ais_real(fy)
        t0 = time.monotonic()
        if self._page_id() != "ais" or self._has_dialog():
            self.open_ais()
        page = self.page
        pan = self._sensitive[0]

        with self._step("select_fy", "Pick the financial year"):
            page.wait_for_selector("#ais-fy-select")
            options = page.eval_on_selector_all("#ais-fy-select option", "os => os.map(o => o.value)")
            fy = fy or (options[0] if options else None)
            if fy not in options:
                raise self._stop("fy_not_available", f"FY {fy} is not offered; the portal has {options}.")
            if page.input_value("#ais-fy-select") != fy:
                self._pause()
                page.select_option("#ais-fy-select", fy)
            # the download panel shows the chosen year once its data has loaded
            page.wait_for_function("fy => document.querySelector('#ais-download-panel')?.innerText.includes('FY ' + fy)"
                                   " && !!document.querySelector('#ais-totals')", arg=fy)

        def fetch_doc(doc, started):
            fmt = doc.upper()
            with self._step("download", f"Download AIS ({fmt})"):
                download = self._trigger_download(["#ais-download", f"#ais-download-{doc}"], f"the AIS {fmt} download")
            with self._step("check", "Check the AIS file" if doc == "json" else f"Check the AIS {fmt}"):
                if doc == "json":
                    saved, data = self._check_and_store(
                        download, kind="ais", period=f"FY{fy}",
                        check=lambda f: check_ais_json(f, pan, fy),
                        final_path=storage.ais_path(self.config.media_dir, pan, fy),
                        family_glob="AIS_*.json", t0=started)
                    saved.details = {"assessment_year": data.get("assessment_year"), "totals": data.get("totals")}
                else:
                    saved, data = self._check_and_store(
                        download, kind="ais_pdf", period=f"FY{fy}",
                        check=lambda f: check_ais_pdf(f, pan),
                        final_path=storage.ais_path(self.config.media_dir, pan, fy, ext="pdf"),
                        family_glob="AIS_*.pdf", t0=started)
                    saved.details = {"encrypted": bool(data.get("encrypted")), "pages": data.get("pages")}
            return saved

        return self._fetch_ais_docs(fetch_doc, fy, t0)

    def open_filed_returns(self):
        """e-File -> Income Tax Returns -> View Filed Returns, from any logged-in page."""
        if not self._is_mock():
            with self._step("open_returns", "Open View Filed Returns"):
                self.page.bring_to_front()
                self._portal_call("open_returns", real_portal.open_filed_returns, self.page,
                                  assist=self._llm_assist)
            return
        with self._step("open_returns", "Open View Filed Returns"):
            menu = self._open_filed_returns_menu
            self._navigate("filed-returns", goal="Reach the View Filed Returns page "
                           "(e-File > Income Tax Returns > View Filed Returns).",
                           known={"dashboard": menu, "ais": menu, "profile": menu})

    def fetch_filed_returns(self, years=None, on_saved=None):
        """Download the documents in config.return_docs (default: form, receipt and JSON) for every
        return filed for the newest `years` assessment years (None = config.return_years; 0 = all).

        Each file is checked against the card it came from (PAN and acknowledgement number)
        and stored under media/tax_fetch/<PAN>/AY<year>/. Identical files are not stored twice.
        """
        if years is None:
            years = self.config.return_years
        if not self._is_mock():
            return self._fetch_filed_returns_real(years, on_saved)
        if self._page_id() != "filed-returns" or self._has_dialog():
            self.open_filed_returns()
        pan = self._sensitive[0]

        with self._step("read_returns", "Read the filed returns list"):
            self.page.wait_for_selector("#filed-returns-list")
            cards = self.page.eval_on_selector_all(".return-card", """els => els.map(e => {
                const f = n => (e.querySelector(`[data-field=${n}]`)?.textContent || '').trim();
                return {assessment_year: e.dataset.ay, ack_no: e.dataset.ack, itr_form: e.dataset.form,
                        filing_type: f('filing-type'), filing_date: f('filing-date'), status: f('status')};
            })""")
            cards.sort(key=lambda c: c["assessment_year"], reverse=True)  # newest first
            self._record("read_returns", "ok", f"{len(cards)} returns: "
                         + ", ".join(f"AY {c['assessment_year']}" for c in cards))

        # The newest `years` assessment years, with every return filed for them (an original
        # and a revised return share one year), as on the live portal.
        newest_ays = sorted({c["assessment_year"] for c in cards}, reverse=True)[:years] if years else None
        chosen = [c for c in cards if newest_ays is None or c["assessment_year"] in newest_ays]
        files = []
        for card in chosen:
            ay, ack = card["assessment_year"], card["ack_no"]
            for doc, label in self._return_docs():
                saved = self._already_saved(card, doc, pan)
                if saved:
                    files.append(saved)
                    if on_saved:
                        on_saved(saved, card)
                    continue
                t0 = time.monotonic()
                with self._step("download", f"AY {ay}: {label}"):
                    download = self._trigger_download([f"#download-{doc}-{ack}"], f"the {label} file")
                if doc == "json":
                    check = lambda f, ack=ack, ay=ay: check_return_json(f, pan, ack, ay)
                else:
                    check = lambda f, ack=ack: check_return_pdf(f, pan, ack)
                with self._step("check", f"AY {ay}: check {label.split()[-1]}"):
                    saved, _ = self._check_and_store(
                        download, kind=f"itr_{doc}", period=f"AY{ay}", check=check,
                        final_path=storage.return_path(self.config.media_dir, pan, ay, doc,
                                                       card["itr_form"], ack),
                        family_glob=None, t0=t0)
                saved.details = {"ack_no": ack, "itr_form": card["itr_form"]}
                files.append(saved)
                if on_saved:
                    on_saved(saved, card)
            self._form_from_json(card, files, pan, on_saved)

        result = FiledReturnsResult(returns=cards, files=files, years=list(dict.fromkeys(c["assessment_year"] for c in chosen)))
        self._name_from_returns(result, pan)
        self._record("done", "done", f"{len(result.years)} years, {len(files)} files "
                     f"({len(result.new_files)} new, {len(files) - len(result.new_files)} unchanged)")
        return result

    # ------------------------------------------------------- shared download steps

    def _trigger_download(self, click_selectors, what):
        """Click through to a download; solve the CAPTCHA if the portal shows one."""
        self._downloads.clear()
        self._pause()
        for sel in click_selectors:
            self._click(sel)
        # Either a CAPTCHA popup appears or the download starts straight away.
        self._wait_for(lambda: self._downloads or self._visible("#captcha-modal"), f"CAPTCHA or {what}")
        if not self._downloads:
            self._solve_captcha()
        return self._wait_for(lambda: self._downloads and self._downloads[0], what)

    def _check_and_store(self, download, kind, period, check, final_path, family_glob, t0):
        """Save to a temp file, run `check`, then store it (or note it is unchanged).

        `final_path` and `period` may each be a value or a function of the parsed file data,
        so a real portal (which does not tell us the year up front) can decide where a file
        goes from what the file itself says.
        """
        pan = self._sensitive[0]
        with tempfile.TemporaryDirectory(prefix="taxfetch-") as tmp_dir:
            tmp = Path(tmp_dir) / "download"
            download.save_as(str(tmp))
            if storage.unwrap_java_pdf(tmp):
                self._record("check", "ok", f"{download.suggested_filename}: the portal wrapped the PDF "
                                            "in a Java object; saved the plain PDF")
            try:
                data = check(tmp)
            except CheckFailed as e:
                label = f"{kind}.bin" if callable(final_path) else Path(final_path).name
                kept = storage.reject(tmp, self.config.media_dir, label)
                raise self._stop("file_check_failed",
                                 f"{download.suggested_filename}: {e} (kept at {kept})") from e
            resolved = Path(final_path(data) if callable(final_path) else final_path)
            resolved_period = period(data) if callable(period) else period
            size = tmp.stat().st_size
            digest = storage.sha256_of(tmp)
            path, unchanged = storage.store_versioned(tmp, resolved, self.config.media_dir, family_glob)
        saved = SavedFile(kind=kind, pan=pan, period=resolved_period, path=str(path), size=size, sha256=digest,
                          portal_filename=download.suggested_filename,
                          seconds=round(time.monotonic() - t0, 2), unchanged=unchanged)
        note = "unchanged, already saved" if unchanged else "saved"
        self._record("saved", "done", f"{Path(path).name} · {size} bytes · {note} · sha256 {digest[:12]}…")
        return saved, data

    def _open_filed_returns_menu(self):
        """Hover e-File, hover Income Tax Returns, click View Filed Returns (like a person would)."""
        page = self.page
        page.hover("#nav-efile")
        page.hover("#nav-efile-itr")
        link = page.locator("#nav-view-filed-returns")
        try:
            link.wait_for(state="visible", timeout=3000)
        except PlaywrightTimeout:
            # hover menus can be fussy; fall back to clicking the menu buttons
            page.mouse.move(0, 0)
            self._click("#nav-efile")
            self._click("#nav-efile-itr")
        self._click("#nav-view-filed-returns")

    def _solve_captcha(self):
        """Fill the CAPTCHA popup and press Proceed.

        test: one try with the portal's canned answer. ddddocr / auto: ddddocr / the Claude Code
        CLI reads the image and the agent types it, retrying on a fresh image each time the
        portal rejects it, then hands over to a person if one is available. human: show the
        image to a person in the 'Needs you' inbox. A rejected answer reloads the image, so
        each retry reads a new one."""
        mode = self.config.effective_captcha_mode()
        machine = mode in MACHINE_CAPTCHA_MODES
        reader = self._get_captcha_reader() if machine else None
        fallback = self._human_fallback()
        if machine and reader is None:                 # asked for, but the tool is not installed
            tool = "ddddocr (run ./start.sh to set it up)" if mode == "ddddocr" else "Claude Code CLI"
            if not fallback:
                raise self._give_up_captcha(f"No {tool} for reading the CAPTCHA")
            self._record("captcha", "ok", f"No {tool} for reading the CAPTCHA; asking a person")
            mode, machine = "human", False
        name = self._reader_name() if machine else ""
        machine_tries = self._machine_captcha_tries() if machine else 0
        human_tries = (self.config.max_human_captcha_tries
                       if (mode == "human" or (self.ask_human and (not machine or fallback))) else 0)
        tries = machine_tries + human_tries if mode != "test" else 1
        label = {"test": " (test mode)", "human": " (asking a person)"}.get(mode, f" (reading it with {name})")
        with self._step("captcha", "Solve the CAPTCHA" + label):
            for attempt in range(1, tries + 1):
                self.page.wait_for_selector("#captcha-image")
                if machine and attempt > machine_tries:
                    self._record("captcha", "ok", f"{name} did not get the CAPTCHA through; asking a person")
                    machine = False
                if machine:
                    image = self.page.locator("#captcha-image").screenshot()
                    try:
                        answer = reader.read(image)
                    except CaptchaUnavailable as e:
                        if not fallback:
                            raise self._give_up_captcha(f"Could not read the CAPTCHA with {name} ({e})")
                        self._record("captcha", "ok", f"{name} could not read the CAPTCHA ({e}); asking a person")
                        machine = False                # stop using the reader for the rest of the run
                        answer = self.ask_human("captcha", "Type the characters in the CAPTCHA image", image)
                    else:
                        self._record("captcha", "ok",
                                     f"{name} read the CAPTCHA image" if answer
                                     else f"{name} could not make out the CAPTCHA; submitting to reload it")
                elif mode != "test":
                    if not self.ask_human:
                        raise self._stop("captcha_needed", "The CAPTCHA needs a person and none is available.")
                    image = self.page.locator("#captcha-image").screenshot()
                    answer = self.ask_human("captcha", "Type the characters in the CAPTCHA image", image)
                else:
                    answer = self.config.test_captcha
                old_src = self._captcha_src()
                self._pause()
                self.page.fill("#captcha-input", answer or "")
                self._click("#captcha-proceed")
                # A rejection loads a new image; an error left over from an earlier try does not count.
                rejected = lambda: (self._visible("#captcha-error") and self._captcha_src() not in (None, old_src))
                self._wait_for(lambda: self._downloads or rejected() or not self._visible("#captcha-modal"),
                               "the CAPTCHA result")
                if self._downloads:
                    return
                if rejected():
                    msg = self.page.inner_text("#captcha-error").strip()
                    self._record("captcha", "retry" if attempt < tries else "stopped",
                                 f"Attempt {attempt} rejected: {msg}")
                    continue
                return  # modal closed; the download event should follow
            if machine and not fallback:
                raise self._give_up_captcha(f"{name} did not get the CAPTCHA through in {tries} tries")
            raise self._stop("captcha_rejected", "The portal rejected the CAPTCHA answer"
                             + (f" {tries} times." if mode != "test" else " (is the portal in CAPTCHA_MODE=test?)."))

    # -------------------------------------------------------------- navigation

    def _navigate(self, target, goal, known, max_hops=8):
        """Move toward `target`.

        navigation="llm": Claude chooses every move (the default).
        navigation="fixed": `known` maps a page id to a selector or function; Claude only elsewhere.
        Arrival is always checked by code (the page id), never taken from the LLM's word.
        """
        use_fixed = self.config.navigation == "fixed"
        if not use_fixed and self.navigator is None:
            if not self._fallback_noted:
                self._record("llm", "skipped", "No LLM available: using the fixed route instead.")
                self._fallback_noted = True
            use_fixed = True
        history = []
        for _ in range(max_hops):
            self._wait_for_page_id()
            pid = self._page_id()
            self._raise_if_stop_page(pid)
            if pid in ("login-pan", "login"):
                raise self._stop("session_expired", "The portal sent us back to the login page.")
            blocked = self._has_dialog()
            if pid == target and not blocked:
                return
            if use_fixed and pid in known and not blocked:
                self._pause()
                action = known[pid]
                action() if callable(action) else self._click(action)
                self._settle(pid, had_dialog=False)
                continue
            history.append(self._llm_step(goal, history))
            if self.last_llm_action == "done" and self._page_id() != target:
                history.append(f"The agent checked: this is page '{self._page_id()}', not the goal yet.")
        raise self._stop("unexpected_screen", f"Could not reach '{target}' after {max_hops} moves.")

    def _guard_llm_payload(self, goal, page_text, elements, history, tabs):
        """Last check before anything reaches the LLM: the payload must carry no identity (PAN,
        email, Aadhaar, or the taxpayer's own name/PAN). _collect already redacts; this proves it,
        re-redacts anything that slipped through, and stops the run if it still cannot be cleaned.
        The goal strings are fixed code, never personal data."""
        def blob(pt, els, hist, tbs):
            return " ".join([goal, pt, *(e.text for e in els), *(o for e in els for o in e.options),
                             *map(str, hist), *tbs])
        secret = getattr(self, "_password", "")
        secret = secret if len(secret) >= 4 else ""
        def leaks(b):
            return scan_for_pii(b, self._sensitive) or (secret and secret.lower() in b.lower())
        if not leaks(blob(page_text, elements, history, tabs)):
            return page_text, elements, history, tabs
        self._pii_scrubs += 1
        self._record("llm", "ok", "PII guard: re-redacting personal data the fixed redaction missed "
                                  "before sending anything to the LLM.")
        hide = (lambda s: re.sub(re.escape(secret), "[SECRET]", s, flags=re.I)) if secret else (lambda s: s)
        scrub = lambda s: redact(hide(str(s)), self._sensitive)
        page_text = scrub(page_text)
        elements = [Element(e.ref, e.role, scrub(e.text), e.opens_menu, e.menu_open,
                            tuple(scrub(o) for o in e.options)) for e in elements]
        history = [scrub(h) for h in history]
        tabs = [scrub(t) for t in tabs]
        if leaks(blob(page_text, elements, history, tabs)):
            raise self._stop("pii_guard", "Personal data could not be fully redacted for the LLM; "
                                          "stopping rather than risk sending it.")
        return page_text, elements, history, tabs

    def _llm_step(self, goal, history=(), page=None):
        """Ask the navigator for one move, check it, do it. Returns a one-line note of the move
        (what was done and what the agent saw afterwards), for the LLM's next turn.

        `page`: the tab to work on (default the main page). The live portal passes its tabs;
        there the wait after a move is a plain load-settle (no data-page ids).
        self.last_llm_action is set to the move's action ("done" = the LLM says the goal is
        reached; the caller checks)."""
        tab = page or self.page
        self.last_llm_action = None
        if self.navigator is None:
            raise self._stop("unexpected_screen",
                             f"Unknown screen '{self._page_id()}' and no LLM navigator configured.")
        if self.llm_steps >= self.config.max_llm_steps:
            raise self._stop("too_many_llm_steps", "The LLM was asked too many times in one run.")
        self.llm_steps += 1

        if page is None:
            self.page.wait_for_load_state("networkidle")  # read the page once it has settled
        else:
            real_portal._settle(tab, 15000, 500)
        elements, page_text = self._collect(tab)
        tabs = self._open_tabs()
        page_text, elements, history, tabs = self._guard_llm_payload(goal, page_text, elements, list(history), tabs)
        try:
            decision = self.navigator.decide(goal, page_text, elements, history=history, tabs=tabs)
        except NavigatorError as e:
            raise self._stop("llm_error", str(e)) from e
        act = decision.action
        self.last_llm_action = act
        where = self._where(tab, page)

        if act == "unsure":
            raise self._stop("llm_unsure", f"LLM was unsure: {decision.reason}")
        if act == "done":
            self._record("llm", "ok", f"LLM says the goal is reached: {decision.reason}")
            return f"On '{where}' you said the goal is reached."
        if act in ("scroll", "close_popup", "back", "switch_tab"):
            return self._llm_page_move(tab, page, decision, where, tabs)

        return self._llm_do(tab, page, decision, elements, where)

    def _llm_do(self, tab, page, decision, elements, where):
        """Do an element move (click / hover / select) the LLM chose from `elements`, after the
        same checks for both tiers: the control exists, is not a blocked action, and is still on
        screen. Returns the one-line note for the LLM's history."""
        act = decision.action
        chosen = next((e for e in elements if e.ref == decision.element), None)
        if chosen is None:
            raise self._stop("llm_unsure", f"LLM chose {act} without a control on screen: {decision.reason}")
        if BLOCKED_RE.search(chosen.text) or (act == "select" and BLOCKED_RE.search(decision.option or "")):
            raise self._stop("llm_unsure", f"LLM picked a blocked action '{chosen.text}'.")

        # The LLM call takes seconds and the page may have re-rendered meanwhile, so find the
        # chosen element again (same role and text) instead of trusting the old tag.
        self._pause()
        fresh, _ = self._collect(tab)
        match = next((e for e in fresh if e.role == chosen.role and e.text == chosen.text), None)
        if match is None:
            raise self._stop("screen_changed", f"'{chosen.text}' is no longer on screen.")
        before = self._page_id() if page is None else where
        had_dialog = self._has_dialog() if page is None else False
        selector = f"[data-agent-ref='{match.ref}']"
        if act == "hover" or (act == "click" and match.opens_menu):
            # Menus open on hover; a click would open it and immediately toggle it shut.
            verb = "opened the menu" if match.opens_menu else "hovered over"
            self._record("llm", "ok", f"LLM {verb} '{chosen.text}': {decision.reason}")
            try:
                tab.hover(selector, timeout=5000)
            except PlaywrightTimeout as e:
                raise self._stop("element_missing", f"Could not point at {chosen.text!r}.") from e
            tab.wait_for_timeout(400)
        elif act == "select":
            option = (decision.option or "").strip()
            verb = f"chose '{option}' in"
            self._record("llm", "ok", f"LLM chose '{option}' in '{chosen.text}': {decision.reason}")
            try:
                tab.select_option(selector, label=option, timeout=5000)
            except PlaywrightError:
                try:
                    tab.select_option(selector, value=option, timeout=5000)
                except PlaywrightError as e:
                    raise self._stop("element_missing", f"No option {option!r} in {chosen.text!r}.") from e
            real_portal._settle(tab, 15000, 1000)
        else:
            verb = "clicked"
            self._record("llm", "ok", f"LLM clicked '{chosen.text}': {decision.reason}")
            self._click(selector, tab)
            if page is None:
                self._settle(before, had_dialog)
            else:
                real_portal._settle(tab, 15000, 1500)
        return f"On '{before}' you {verb} '{chosen.text}'; now on '{self._where(tab, page)}'."

    def _llm_page_move(self, tab, page, decision, where, tabs):
        act = decision.action
        if act == "scroll":
            up = (decision.option or "").lower().startswith("up")
            self._record("llm", "ok", f"LLM scrolled {'up' if up else 'down'}: {decision.reason}")
            tab.mouse.wheel(0, -700 if up else 700)
            tab.wait_for_timeout(600)
            return f"On '{where}' you scrolled {'up' if up else 'down'}."
        if act == "close_popup":
            self._record("llm", "ok", f"LLM closed a popup (Escape): {decision.reason}")
            tab.keyboard.press("Escape")
            tab.wait_for_timeout(600)
            return f"On '{where}' you pressed Escape to close a popup."
        if act == "back":
            self._record("llm", "ok", f"LLM went back: {decision.reason}")
            try:
                tab.go_back(wait_until="domcontentloaded", timeout=15000)
            except PlaywrightError:
                pass
            real_portal.dismiss_logout_prompt(tab, lambda m: None)    # stay logged in
            real_portal._settle(tab, 15000, 1000)
            return f"From '{where}' you went back; now on '{self._where(tab, page)}'."
        # switch_tab
        pages = [p for p in self._context.pages if not p.is_closed()]
        n = decision.element or 0
        if not 1 <= n <= len(pages):
            raise self._stop("llm_unsure", f"LLM chose tab {n}, but {len(tabs)} tabs are open.")
        self._llm_switch_to = pages[n - 1]
        self._record("llm", "ok", f"LLM switched to tab {n} ({tabs[n - 1]}): {decision.reason}")
        pages[n - 1].bring_to_front()
        return f"You switched to tab {n} ({tabs[n - 1]})."

    def _where(self, tab, page):
        """Where a tab is, for the LLM's history: the page id, or the URL path without a query."""
        if page is None:
            return self._page_id()
        try:
            return redact(tab.url.split("?")[0], self._sensitive)
        except PlaywrightError:
            return "?"

    def _open_tabs(self):
        """The open tabs as '<host><path> — <title>', redacted."""
        out = []
        for p in self._context.pages if self._context else []:
            try:
                if p.is_closed():
                    continue
                title = (p.title() or "")[:60]
                out.append(redact(f"{p.url.split('?')[0]} — {title}", self._sensitive))
            except PlaywrightError:
                continue
        return out

    def _collect(self, page=None):
        """Tag the controls on screen; return them and the page text, both redacted."""
        self._learn_names(page or self.page)
        seen = (page or self.page).evaluate(_COLLECT_JS)
        elements = [Element(e["ref"], e["role"], redact(e["text"], self._sensitive),
                            opens_menu=e["opensMenu"], menu_open=e["menuOpen"],
                            options=tuple(redact(o, self._sensitive) for o in e.get("options") or ()))
                    for e in seen["elements"]]
        return elements, redact(seen["text"], self._sensitive)

    def _click(self, selector, page=None):
        try:
            (page or self.page).click(selector, timeout=5000)
        except PlaywrightTimeout as e:
            raise self._stop("element_missing", f"Could not click {selector}.") from e

    # ---------------------------------------------------- real-portal fetching

    def _fetch_filed_returns_real(self, years=0, on_saved=None):
        """Live portal: View Filed Returns -> every card (or the newest `years`) -> the documents
        in config.return_docs (default: Download Form, Receipt and JSON). Each file is checked against its card (PAN, and the acknowledgement
        number when the file can be read) and stored under media/tax_fetch/<PAN>/AY<year>/.
        A document that fails is listed in result.failed and the rest carry on."""
        pan = self._sensitive[0]
        self.open_filed_returns()
        page = self.page
        log = lambda step: (lambda m: self._record(step, "ok", redact(str(m), self._sensitive)[:2000]))

        with self._step("read_returns", "Read the filed returns list"):
            real_portal.wait_for_return_cards(page)          # the cards load after the page heading
            n = real_portal.show_all_filings(page, log("read_returns"))
            cards = real_portal.read_return_cards(page)
            if not cards and not real_portal.portal_says_no_returns(page) and self._llm_assist(
                    page, "Show the list of filed returns: the cards with A.Y., ITR form and acknowledgement "
                          "number, and their Download Form / Receipt / JSON buttons.",
                    lambda: bool(real_portal.read_return_cards(page))):
                cards = real_portal.read_return_cards(page)
            if not cards and not real_portal.portal_says_no_returns(page):
                # Not "no returns filed": the list never showed. Say so instead of "done, 0 files".
                log("read_returns")("Details for fixing this:\n" + real_portal.dump_controls(page))
                raise self._stop("returns_list_missing",
                                 "View Filed Returns opened but no filing cards appeared within 15 s.")
            self._record("read_returns", "ok", f"{n or len(cards)} filings listed: "
                         + ", ".join(f"AY {c['assessment_year']} {c['itr_form']}" for c in cards))

        all_cards, files, failed, done_acks = [], [], [], set()
        while True:
            for card in cards:
                if card["ack_no"] in done_acks:
                    continue
                fetched_ays = {c["assessment_year"] for c in all_cards}
                if years and card["assessment_year"] not in fetched_ays and len(fetched_ays) >= years:
                    continue                         # only the newest `years` assessment years
                done_acks.add(card["ack_no"])
                all_cards.append(card)
                for doc, label in self._return_docs():
                    if doc not in card["docs"] and card["docs"]:
                        # Older returns may have no JSON on the portal: nothing to fetch, not a failure.
                        self._record("download", "skipped",
                                     f"AY {card['assessment_year']}: the portal offers no '{label}' for this return")
                        continue
                    saved = self._already_saved(card, doc, pan)
                    if saved:
                        files.append(saved)
                        if on_saved:
                            on_saved(saved, card)
                        continue
                    try:
                        saved = self._fetch_return_doc(card, doc, label, pan)
                    except AgentStopped as e:
                        if e.code not in YEAR_ONLY_STOPS | {"element_missing"}:
                            raise
                        failed.append(f"AY {card['assessment_year']} {label}: {e.code}")
                        continue
                    files.append(saved)
                    if on_saved:
                        on_saved(saved, card)
                self._form_from_json(card, files, pan, on_saved, failed)
                # re-tag after each card: downloads can re-render the list
                cards = real_portal.read_return_cards(page) or cards
            if years and len({c["assessment_year"] for c in all_cards}) >= years:
                break
            if not self._portal_call("read_returns", real_portal.next_returns_page, page,
                                     assist=self._llm_assist):
                break
            real_portal.show_all_filings(page, log("read_returns"))
            cards = real_portal.read_return_cards(page)
            if not cards or all(c["ack_no"] in done_acks for c in cards):
                break

        if not files and failed:
            raise self._stop("download_missing", "No filed-return document could be fetched: " + "; ".join(failed))
        result = FiledReturnsResult(returns=all_cards, files=files,
                                    years=sorted({c["assessment_year"] for c in all_cards}, reverse=True),
                                    failed=failed)
        self._name_from_returns(result, pan)
        self._record("done", "done", f"{len(all_cards)} returns, {len(files)} files "
                     f"({len(result.new_files)} new, {len(files) - len(result.new_files)} unchanged)"
                     + (f"; not fetched: {'; '.join(failed)}" if failed else ""))
        return result

    def _return_docs(self):
        """(doc, button label) pairs to fetch per filed return, from config.return_docs."""
        wanted = set(self.config.return_docs or ("json",))
        unknown = wanted - {d for d, _ in RETURN_DOCS}
        if unknown:
            raise self._stop("bad_config", f"Unknown TAX_FETCH_RETURN_DOCS value(s): {sorted(unknown)} "
                             "(use form, receipt, json).")
        return [(d, label) for d, label in RETURN_DOCS if d in wanted]

    def _name_from_returns(self, result, pan):
        """The taxpayer's full name as filed, from the newest ITR JSON (PersonalInfo.AssesseeName).

        The e-Filing header cuts long names short ("SAGAR ... CHATTE..."), so the filed return is
        the better source. Sets portal_name (the worker saves it on the customer) when no name
        was read yet or the one read looks cut short."""
        if self.portal_name and not self.portal_name.rstrip().endswith("..."):
            return
        for saved in result.files:                       # newest return first
            if saved.kind != "itr_json":
                continue
            name = checks.name_from_itr_json(saved.path, pan)
            if name:
                self.portal_name = name
                if name not in self._sensitive:
                    self._sensitive.append(name)
                self._record("read_returns", "ok", f"Taxpayer name read from the filed ITR ({saved.period})")
                return

    def _form_from_json(self, card, files, pan, on_saved=None, failed=None):
        """Build this filing's ITR PDF from its JSON (itr_pdf.py) instead of downloading the
        portal's (~75-90 s). Reuses the PDF already built from the same JSON. A failure is noted
        (in `failed` when given) and never stops the run: the receipt and JSON are saved."""
        if not self.config.return_form_from_json:
            return None
        ay, ack = card["assessment_year"], card["ack_no"]
        source = next((f for f in reversed(files)
                       if f.kind == "itr_json" and f.details.get("ack_no") == ack), None)
        if source is None:
            return None
        final = storage.return_path(self.config.media_dir, pan, ay, "form_json", card["itr_form"] or "ITR", ack)
        details = {"ack_no": ack, "itr_form": card["itr_form"], "built_from": Path(source.path).name}
        t0 = time.monotonic()
        with self._step("check", f"AY {ay}: build the ITR PDF from the JSON"):
            try:
                if (final.exists() and storage.looks_complete(final, "form")
                        and final.stat().st_mtime >= Path(source.path).stat().st_mtime):
                    self._record("saved", "done", f"AY {ay}: {final.name} already built from this JSON")
                    saved = SavedFile(kind="itr_form_json", pan=pan, period=f"AY{ay}", path=str(final),
                                      size=final.stat().st_size, sha256=storage.sha256_of(final),
                                      portal_filename=final.name, seconds=0.0, unchanged=True, details=details)
                else:
                    import json as _json
                    from .itr_pdf import render_itr_pdf

                    with open(source.path, encoding="utf-8") as fh:
                        data = _json.load(fh)
                    pdf = render_itr_pdf(data, ack_no=ack, filing_date=card.get("filing_date") or None,
                                         itr_form=card["itr_form"] or None, assessment_year=ay)
                    with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:
                        tmp.write(pdf)
                    storage.store(tmp.name, final, self.config.media_dir)
                    saved = SavedFile(kind="itr_form_json", pan=pan, period=f"AY{ay}", path=str(final),
                                      size=len(pdf), sha256=storage.sha256_of(final), portal_filename=final.name,
                                      seconds=round(time.monotonic() - t0, 2), details=details)
                    self._record("saved", "done", f"{final.name} · {len(pdf)} bytes · built from "
                                                  f"{details['built_from']} in {saved.seconds:.1f} s")
            except Exception as e:              # a bad or unexpected JSON must not end the run
                note = f"AY {ay} ITR PDF from JSON: {type(e).__name__}"
                self._record("check", "ok", f"Could not build the ITR PDF from the JSON ({type(e).__name__}: "
                                            f"{str(e)[:200]}); the receipt and JSON are saved")
                if failed is not None:
                    failed.append(note)
                return None
        files.append(saved)
        if on_saved:
            on_saved(saved, card)
        return saved

    def _already_saved(self, card, doc, pan):
        """The stored copy of this filing's document, as an unchanged SavedFile, or None when it
        must be downloaded (not saved yet, looks broken, or TAX_FETCH_SKIP_SAVED_RETURNS=0)."""
        if not self.config.skip_saved_returns:
            return None
        ay, ack = card["assessment_year"], card["ack_no"]
        final = storage.return_path(self.config.media_dir, pan, ay, doc, card["itr_form"] or "ITR", ack)
        versions = storage.versions_of(final)
        if not versions:
            return None
        latest = max(versions, key=lambda p: p.stat().st_mtime)
        if not storage.looks_complete(latest, doc):
            return None
        self._record("saved", "done", f"AY {ay}: {latest.name} already saved; not downloaded again")
        return SavedFile(kind=f"itr_{doc}", pan=pan, period=f"AY{ay}", path=str(latest),
                         size=latest.stat().st_size, sha256=storage.sha256_of(latest),
                         portal_filename=latest.name, seconds=0.0, unchanged=True,
                         details={"ack_no": ack, "itr_form": card["itr_form"]})

    def _fetch_return_doc(self, card, doc, label, pan):
        ay, ack = card["assessment_year"], card["ack_no"]
        t0 = time.monotonic()
        with self._step("download", f"AY {ay}: {label}"):
            download = self._portal_call(
                "download", real_portal.download_return_doc, self.page, card, doc,
                ask_captcha=self._captcha_callback(), captcha_tries=self._captcha_tries(),
                assist=self._llm_assist)
        with self._step("check", f"AY {ay}: check {label.split()[-1]}"):
            saved, _ = self._check_and_store(
                download, kind=f"itr_{doc}", period=f"AY{ay}",
                check=lambda f: check_return_download(f, pan, ack, doc),
                final_path=storage.return_path(self.config.media_dir, pan, ay, doc,
                                               card["itr_form"] or "ITR", ack),
                family_glob=None, t0=t0)
        saved.details = {"ack_no": ack, "itr_form": card["itr_form"]}
        return saved

    def _is_mock(self):
        kind = self.config.portal_kind
        if kind in ("mock", "real"):
            return kind == "mock"
        try:   # auto: the bundled mock portal always sets a <body data-page> attribute.
            return bool(self.page.evaluate(
                "!!(document.body && document.body.dataset && document.body.dataset.page)"))
        except PlaywrightError:
            return False

    def _enter_otp(self):
        """Mock portal OTP step (the live portal's OTP is handled in real_portal.login)."""
        if self.config.effective_otp_mode() == "human":
            if not self.ask_human:
                raise self._stop("otp_needed", "The portal asked for an OTP and no person is available.")
            otp = self.ask_human("otp", "Enter the OTP sent to the taxpayer's mobile", None)
        else:
            otp = self.config.test_otp
        self._record("otp", "ok", "Entering OTP")
        self._pause()
        self.page.fill("#otp", otp)
        self.page.click("#otp-continue")
        self._wait_until("p !== 'login-otp' || !!document.querySelector('#login-error')")
        if self._page_id() == "login-otp":
            raise self._stop("wrong_otp", self._error_text())

    def _url(self, path):
        return self.config.portal_url.rstrip("/") + path

    def _page_id(self):
        try:
            return self.page.evaluate(_PAGE_ID_JS)
        except PlaywrightError:
            return ""

    def _captcha_src(self):
        return self.page.evaluate("document.querySelector('#captcha-image')?.getAttribute('src') ?? null")

    def _visible(self, selector):
        loc = self.page.locator(selector)
        return loc.count() > 0 and loc.first.is_visible()

    def _wait_for(self, condition, what, timeout_ms=None):
        """Poll a Python-side condition (e.g. "a download arrived") while the page keeps running."""
        deadline = time.monotonic() + (timeout_ms or self.config.timeout_ms) / 1000
        while time.monotonic() < deadline:
            value = condition()
            if value:
                return value
            self.page.wait_for_timeout(100)
        code = "download_missing" if "download" in what else "timeout"
        raise self._stop(code, f"Timed out waiting for {what}.")

    def _has_dialog(self):
        return self.page.locator("[role=dialog][aria-modal=true]").count() > 0

    def _wait_for_page(self, *ids):
        self._wait_until(" || ".join(f"p === '{i}'" for i in ids))

    def _wait_until(self, condition):
        try:
            self.page.wait_for_function(f"() => {{ const p = {_PAGE_ID_JS.strip()}; return {condition}; }}")
        except PlaywrightTimeout as e:
            raise self._stop("timeout", f"Timed out waiting on page '{self._page_id()}'.") from e

    def _settle(self, previous_page, had_dialog):
        """After a click: wait until a page id is showing again and either it changed, or the
        popup that was open has closed. (While one page unmounts and the next mounts the id is
        briefly empty, which must not count as "changed".)"""
        try:
            self.page.wait_for_function(
                f"([prev, hadDialog]) => {{ const p = {_PAGE_ID_JS.strip()};"
                " const dialog = !!document.querySelector('[role=dialog][aria-modal=true]');"
                " return p !== '' && (p !== prev || (hadDialog && !dialog)); }",
                arg=[previous_page, had_dialog], timeout=5000)
        except PlaywrightTimeout:
            pass
        self.page.wait_for_load_state("networkidle")

    def _wait_for_page_id(self):
        try:
            self.page.wait_for_function("() => !!document.body.dataset.page", timeout=5000)
        except PlaywrightTimeout:
            pass

    def _error_text(self):
        loc = self.page.locator("#login-error")
        return (loc.inner_text() if loc.count() else "No error message shown.").strip()

    def _raise_if_stop_page(self, pid):
        if pid in STOP_PAGES:
            raise self._stop(*STOP_PAGES[pid])
        if not self._is_mock():
            self._raise_if_stop_text()

    def _raise_if_stop_text(self):
        """Real portal: look for lockout / rate-limit wording in the visible page text."""
        try:
            text = (self.page.inner_text("body") or "").lower()
        except PlaywrightError:
            return
        for code, needles in STOP_TEXTS:
            if any(n in text for n in needles):
                raise self._stop(code, f"The portal page says: {code.replace('_', ' ')}.")

    def _pause(self):
        self.page.wait_for_timeout(self.config.action_delay_ms)

    def _stop(self, code, message):
        return AgentStopped(code, message, screenshot=self._screenshot(code))

    def _screenshot(self, label):
        if not self.page:
            return None
        folder = Path(self.config.screenshot_dir)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{datetime.now():%Y%m%d-%H%M%S}-{label}.png"
        # Once the live portal's AIS tab is open, that is where the agent is working.
        target = self._ais_tab if self._ais_tab is not None and not self._ais_tab.is_closed() else self.page
        try:
            target.screenshot(path=str(path), full_page=True)
            return str(path)
        except PlaywrightError:
            return None

    def _record(self, name, status, detail, seconds=None):
        event = {"step": name, "status": status, "detail": detail, "seconds": seconds}
        self.steps.append(event)
        self.on_step(event)

    def _step(self, name, label):
        agent = self

        class _Step:
            def __enter__(self):
                self.t0 = time.monotonic()
                agent._record(name, "running", label)

            def __exit__(self, exc_type, exc, tb):
                took = round(time.monotonic() - self.t0, 2)
                if exc is None:
                    agent._record(name, "done", label, took)
                elif isinstance(exc, AgentStopped):
                    agent._record(name, "stopped", f"{exc.code}: {exc.message}", took)
                elif isinstance(exc, PlaywrightError):
                    # Any other browser failure becomes a clean stop with a screenshot.
                    first_line = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
                    stop = agent._stop("browser_error", first_line)
                    agent._record(name, "stopped", f"browser_error: {first_line}", took)
                    raise stop from exc
                else:
                    agent._record(name, "failed", f"{type(exc).__name__}: {exc}", took)
                return False

        return _Step()
