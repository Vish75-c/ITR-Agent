"""The live Income Tax e-Filing portal (eportal.incometax.gov.in + ais.insight.gov.in).

Ported from taxdocs-django/downloader/portal.py, which logs in and downloads AIS from the
live portal. What makes it work where the generic code did not:

- Browser: the real installed Chrome launched by Playwright with the automation flags
  removed (no `--enable-automation`, no `navigator.webdriver`), Indian locale and timezone.
- Login: tick the consent box AFTER typing the password (otherwise Angular's form state can
  desync), wait until the form is ready plus ~2 s before Continue, and if the portal answers
  "Request is not authenticated" (EF500023) wait and press Continue again. EF500023 is the
  portal's session handshake, not a password check.
- "Dual login detected" (a session still open elsewhere) is answered with "Login Here".
- AIS opens in a NEW TAB on ais.insight.gov.in, sometimes behind a "you will be redirected"
  Yes and a few instruction pages. The download is "Download AIS/TIS" -> the AIS JSON row.

When a fixed step cannot find its element (the portal changed), it can call
`assist(page, goal, done)`: the agent asks Claude for clicks toward `goal` and code checks
`done()`. Login and the CAPTCHA never go through assist.

This module does not import Django or the agent. It takes a Playwright page plus a `log`
callable and raises PortalStop(code, message) to stop the run; the agent turns that into
AgentStopped with a screenshot.
"""

import re
import time

from playwright.sync_api import Error as PWError
from playwright.sync_api import TimeoutError as PWTimeout

LOGIN_URL = "https://eportal.incometax.gov.in/iec/foservices/#/login"

LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--disable-features=IsolateOrigins,site-per-process",
]
IGNORE_DEFAULT_ARGS = ["--enable-automation"]

# Hides the usual automation fingerprints. The real installed Chrome is used and the user
# agent is NOT overridden, so it matches the machine it runs on.
INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
Object.defineProperty(navigator, 'languages', { get: () => ['en-IN', 'en-US', 'en'] });
window.chrome = window.chrome || { runtime: {} };
"""

CONTEXT_OPTIONS = {
    "accept_downloads": True,
    "viewport": {"width": 1440, "height": 860},
    "locale": "en-IN",
    "timezone_id": "Asia/Kolkata",
}

I = re.IGNORECASE
DUAL_LOGIN_RE = re.compile(r"dual login detected|session is currently active in another", I)
LOGOUT_PROMPT_RE = re.compile(r"sure you want to logout|disabled Back, Forward and Refresh", I)
NOT_AUTHENTICATED_RE = re.compile(r"request is not authenticated|EF500023", I)
WRONG_PASSWORD_RE = re.compile(r"invalid password|incorrect password|password (is )?incorrect|"
                               r"invalid (user ?id|credentials)", I)
LOCKED_RE = re.compile(r"account (is |has been )?(locked|blocked)|locked your account|temporarily blocked", I)
OTP_INPUTS = ("input[name*='otp' i]", "input[id*='otp' i]", "input[formcontrolname*='otp' i]",
              "input[placeholder*='OTP' i]")

AIS_DOWNLOAD_TIMEOUT_MS = 180_000     # the portal can take a minute or two to build the file


class PortalStop(Exception):
    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# Browser
# ---------------------------------------------------------------------------

def launch(pw, headless=False, extra_args=(), log=print):
    """Launch the installed Google Chrome (bundled Chromium if Chrome is missing).

    The portal flags headless browsers ("Request is not authenticated"), so keep
    headless=False for real runs. extra_args adds environment-specific flags (e.g.
    --no-sandbox when running as root in a container)."""
    args = LAUNCH_ARGS + list(extra_args)
    try:
        return pw.chromium.launch(headless=headless, channel="chrome", args=args,
                                  ignore_default_args=IGNORE_DEFAULT_ARGS)
    except PWError as e:
        log("Google Chrome not found, using the bundled Chromium instead: " + _short(e))
        return pw.chromium.launch(headless=headless, args=args,
                                  ignore_default_args=IGNORE_DEFAULT_ARGS)


def new_context(browser):
    """A fresh context (no cookies from earlier runs) that looks like an ordinary Chrome."""
    context = browser.new_context(**CONTEXT_OPTIONS)
    context.add_init_script(INIT_SCRIPT)
    return context


# ---------------------------------------------------------------------------
# The taxpayer's name (so it is hidden from the LLM)
# ---------------------------------------------------------------------------

# Keys that hold a person's name wherever they appear in the portal's JSON.
NAME_KEYS = {"firstname", "middlename", "lastname", "surname", "fullname", "assesseename",
             "taxpayername", "nameasperpan", "panname", "displayname", "username_full"}
# Keys that hold a name only inside a record that also carries the PAN / user id.
NAME_KEYS_WITH_PAN = {"name", "username", "assessee", "taxpayer"}
PAN_KEYS = {"pan", "pannumber", "panno", "userid", "loginid", "panadhaaruserid"}
PAN_VALUE_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")


def _plausible_name(v):
    return (isinstance(v, str) and 3 <= len(v.strip()) <= 80
            and re.fullmatch(r"[A-Za-z][A-Za-z .']+", v.strip()) is not None)


def names_in_json(obj):
    """Person names in a portal JSON response (first/last joined too)."""
    out = []

    def walk(o):
        if isinstance(o, dict):
            norm = {re.sub(r"[^a-z_]", "", str(k).lower()): v for k, v in o.items()}
            has_pan = any(k in PAN_KEYS for k in norm) or any(
                isinstance(v, str) and PAN_VALUE_RE.match(v.strip()) for v in norm.values())
            parts = []
            for k, v in norm.items():
                if (k in NAME_KEYS or (has_pan and k in NAME_KEYS_WITH_PAN)) and _plausible_name(v):
                    out.append(v.strip())
                    if k in ("firstname", "middlename", "lastname", "surname"):
                        parts.append(v.strip())
            if len(parts) > 1:
                out.append(" ".join(parts))
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(obj)
    return out


class NameCollector:
    """Collects the portal's own JSON responses and pulls the taxpayer's name from them, so
    it can be redacted before any page text goes to the LLM. Bodies are read later, not
    inside the event handler."""

    URL_RE = re.compile(r"incometax\.gov\.in|insight\.gov\.in", I)

    def __init__(self):
        self._responses = []
        self._names = []

    def on_response(self, resp):
        try:
            if len(self._responses) > 300 or resp.request.resource_type not in ("xhr", "fetch"):
                return
            if not self.URL_RE.search(resp.url) or "json" not in (resp.headers.get("content-type") or ""):
                return
            self._responses.append(resp)
        except Exception:
            pass

    def names(self):
        while self._responses:
            r = self._responses.pop(0)
            try:
                for n in names_in_json(r.json()):
                    if n not in self._names:
                        self._names.append(n)
            except Exception:
                continue
        return list(self._names)


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------

PAN_INPUTS = ["#panAdhaarUserId", "input[placeholder*='user id' i]", "input[placeholder*='PAN' i]",
              "input[formcontrolname*='userid' i]", "input[formcontrolname*='loginid' i]",
              "input[id*='userid' i]", "input[name*='userid' i]", "input[type='text']:not([disabled])"]


def login(page, pan, password, log, *, login_url=LOGIN_URL, ask_otp=None, auth_attempts=3, assist=None):
    """PAN -> secure access message -> password + consent -> (OTP) -> dashboard.

    ask_otp: callable returning the OTP a person typed, or None to let a person type it
    straight into the (visible) browser window. A wrong password, unknown PAN, locked account
    or rejected OTP stops the run and is never retried.

    assist: when the PAN box or the password step is not where expected, the LLM picks
    clicks to get there (it never types; the PAN and password are typed here).
    """
    log("Opening the login page")
    try:
        page.goto(login_url, wait_until="domcontentloaded", timeout=60000)
    except PWError as e:
        raise PortalStop("portal_unreachable", f"Could not open {login_url}: {_short(e)}") from e
    _settle(page, 30000, 2000)

    log("Entering PAN")
    pan_input = find_first_visible(page, PAN_INPUTS, timeout=30000)
    if not pan_input and assist and assist(
            page, "Reach the login form that asks for the PAN / User ID (for example click 'Login'). "
                  "Do not type anything.", lambda: first_visible(page, PAN_INPUTS) is not None):
        pan_input = first_visible(page, PAN_INPUTS)
    if not pan_input:
        log(dump_controls(page))
        raise PortalStop("login_page_not_found", "Could not find the PAN / User ID box on the login page.")
    try:
        pan_input.click(timeout=5000)
    except PWError:
        pass                      # fill() still dispatches the input events the form needs
    pan_input.fill(pan)
    click_advance(page, log, "Continue", fallback_field=pan_input, timeout=10000)

    log("Waiting for the password page")
    pwd = page.locator("input[type='password']").first
    for _ in range(150):
        page.wait_for_timeout(200)
        handle_dual_login(page, log)
        if _visible(pwd):
            break
        text = _body_text(page, 1000)
        if re.search(r"does not exist|not registered|invalid pan", text, I):
            raise PortalStop("unknown_pan", "The portal says this PAN is not registered or invalid.")
        _raise_if_locked(text)
        if re.search(r"/login/sam", page.url, I) or re.search(r"secure access", text, I):
            click_advance(page, log, "Continue")
    else:
        if not (assist and assist(
                page, "The PAN is entered. Get to the step that asks for the password (confirm the "
                      "secure access message if asked). Do not type anything.", lambda: _visible(pwd))):
            log(dump_controls(page))
            raise PortalStop("login_page_not_found", "The password page never appeared.")

    log("Entering the password")
    pwd.fill(password)

    # Tick consent AFTER filling the password, otherwise Angular's form validation can
    # desync and Continue silently does nothing.
    consent = page.locator("input[type='checkbox']:visible").first
    if _visible(consent):
        log("Ticking the secure-access confirmation")
        try:
            consent.check(force=True, timeout=5000)
        except PWError:
            page.evaluate("""() => {
                const cb = document.querySelector('input[type="checkbox"]');
                if (cb && !cb.checked) cb.click();
            }""")

    log("Submitting the login")
    submit_password_continue(page, pwd, log, attempts=auth_attempts)
    _wait_for_dashboard(page, log, ask_otp)

    try:
        page.wait_for_selector("#hamburgerOpen, a#AIS, a#e-File", timeout=10000)
    except PWTimeout:
        pass
    log("Login complete")


def _wait_for_dashboard(page, log, ask_otp):
    started = time.time()
    deadline = started + 60
    otp_handled = False
    while time.time() < deadline:
        handle_dual_login(page, log)
        if not re.search(r"/login(/|$)", page.url):
            return
        text = _body_text(page, 1000)
        if NOT_AUTHENTICATED_RE.search(text) and _visible(page.locator("input[type='password']").first):
            raise PortalStop("not_authenticated",
                             "The portal kept answering 'Request is not authenticated' (EF500023). "
                             "This is the portal's session check, not a wrong password: try again "
                             "in a few minutes, with a visible (not headless) browser.")
        if WRONG_PASSWORD_RE.search(text):
            raise PortalStop("wrong_password", "The portal rejected the password.")
        _raise_if_locked(text)
        if otp_handled and re.search(r"invalid otp|incorrect otp|otp (is )?(invalid|incorrect|expired)", text, I):
            raise PortalStop("wrong_otp", "The portal rejected the OTP.")
        if (not otp_handled and time.time() - started > 3
                and re.search(r"\bOTP\b|one time password", text, I)):
            otp_box = first_visible(page, OTP_INPUTS)
            if otp_box is not None or time.time() - started > 8:
                otp_handled = True
                deadline = time.time() + 300
                _enter_otp(page, otp_box, log, ask_otp)
                continue
        if re.search(r"already logged in|another session|concurrent session|active session|"
                     r"terminate.*session|wish to continue", text, I):
            log("Session prompt detected; confirming")
            if not any(click_exact_button(page, n, log, timeout=1500)
                       for n in ("Login Here", "Continue", "Yes", "Proceed", "OK")):
                click_button_by_name(page, re.compile(r"^(login here|continue|yes|proceed|ok)$", I), log)
            page.wait_for_timeout(800)
        else:
            page.wait_for_timeout(300)
    log(dump_controls(page))
    raise PortalStop("login_unconfirmed", "Login did not complete; still on the login page.")


def _enter_otp(page, otp_box, log, ask_otp):
    """One OTP try. From ask_otp (the 'Needs you' inbox) when available, else a person
    types it in the browser window and the caller keeps waiting."""
    otp = ask_otp() if ask_otp else None
    if not otp:
        log("The portal is asking for an OTP. Type it in the Chrome window; waiting up to 5 minutes.")
        return
    if otp_box is None:
        otp_box = first_visible(page, OTP_INPUTS)
    if otp_box is None:
        raise PortalStop("otp_needed", "The portal asked for an OTP but no OTP box was found.")
    log("Entering the OTP")
    boxes = page.locator("input[maxlength='1']:visible")
    try:
        if boxes.count() >= len(otp):
            for i, ch in enumerate(otp):
                boxes.nth(i).fill(ch)
        else:
            otp_box.fill(otp)
    except PWError as e:
        raise PortalStop("otp_needed", f"Could not type the OTP: {_short(e)}") from e
    page.wait_for_timeout(1000)
    if not any(click_exact_button(page, n, log, timeout=3000) for n in ("Continue", "Verify", "Login", "Submit")):
        click_button_by_name(page, re.compile(r"^(continue|verify|login|submit)$", I), log)


def submit_password_continue(page, pwd_input, log, attempts=3):
    """The portal sometimes shows 'Request is not authenticated' if Continue is clicked too
    soon after filling the form; a slower retry works."""
    wait_for_login_form_ready(page, log)
    for attempt in range(1, attempts + 1):
        if not click_exact_button(page, "Continue", log, timeout=5000):
            log("  Continue did not click; pressing Enter in the password box")
            try:
                pwd_input.press("Enter")
            except PWError:
                pass
        outcome = wait_for_login_submit_result(page)
        if outcome in ("submitted", "rejected"):
            return          # "rejected": the caller stops the run; a wrong password is never resent
        if attempt < attempts:
            log('  the portal said "Request is not authenticated"; retrying slowly'
                if outcome == "auth-error" else "  still on the password page; retrying Continue")
            page.wait_for_timeout(2500)


def wait_for_login_form_ready(page, log):
    log("  waiting for the login form to be ready")
    try:
        page.wait_for_function("""() => {
            const pwd = document.querySelector('input[type="password"]');
            const cb = document.querySelector('input[type="checkbox"]');
            const btn = [...document.querySelectorAll('button')]
              .find((b) => /continue/i.test(b.innerText || ''));
            return pwd && pwd.value && (!cb || cb.checked) && btn && !btn.disabled;
        }""", timeout=5000)
    except PWTimeout:
        pass
    page.wait_for_timeout(2200)


def wait_for_login_submit_result(page):
    deadline = time.time() + 6.5
    pwd = page.locator("input[type='password']").first
    while time.time() < deadline:
        text = _body_text(page, 1000)
        if WRONG_PASSWORD_RE.search(text) or LOCKED_RE.search(text):
            return "rejected"
        if NOT_AUTHENTICATED_RE.search(text):
            return "auth-error"
        if DUAL_LOGIN_RE.search(text):
            return "submitted"
        if not _visible(pwd) or not re.search(r"/login(/|$)", page.url):
            return "submitted"
        page.wait_for_timeout(250)
    return "pending"


LOGIN_HERE_RE = re.compile(r"login here|continue here|proceed here|^\s*(login|proceed|continue)\s*$", I)


def handle_dual_login(page, log):
    if not DUAL_LOGIN_RE.search(_body_text(page, 2000)):
        return False
    log("Dual login prompt detected; clicking Login Here")
    # Hardening: match the button by meaning, not the exact words "Login Here".
    return (click_exact_button(page, "Login Here", log, timeout=4000)
            or click_button_by_name(page, LOGIN_HERE_RE, log))


def dismiss_logout_prompt(page, log):
    """The portal asks 'are you sure you want to logout' after back/refresh. Choose No."""
    if not LOGOUT_PROMPT_RE.search(_body_text(page, 3000)):
        return False
    no = page.get_by_role("button", name=re.compile(r"^no$", I)).first
    if _visible(no):
        log("  dismissing the logout prompt")
        _click(no)
        page.wait_for_timeout(800)
        return True
    return False


def _raise_if_locked(text):
    if LOCKED_RE.search(text):
        raise PortalStop("account_locked", "The portal says this account is locked.")
    if re.search(r"too many (attempts|requests)|exceeded the maximum", text, I):
        raise PortalStop("rate_limited", "The portal says there were too many attempts.")


_HEADER_NAME_JS = """() => {
    // e-Filing header: the name sits just above the user type ("Individual", "HUF", ...).
    const TYPES = /^(individual|huf|company|firm|aop|boi|trust|llp|local authority|ajp|government|tax professional|ca|eri)$/i;
    for (const el of document.querySelectorAll('body *')) {
        const r = el.getBoundingClientRect();
        if (r.top > 160 || r.height < 2 || el.children.length) continue;
        if (!TYPES.test((el.innerText || '').trim())) continue;
        // The element just before the user type, or the text in front of it on the same line.
        const prev = el.previousElementSibling;
        if (prev && (prev.innerText || '').trim()) return (prev.innerText || '').trim().split('\\n')[0];
        let box = el.parentElement;
        for (let i = 0; i < 3 && box; i++, box = box.parentElement) {
            const lines = (box.innerText || '').split('\\n').map((l) => l.trim()).filter(Boolean);
            const k = lines.findIndex((l) => TYPES.test(l));
            if (k > 0) return lines[k - 1];
            const same = lines.find((l) => /(individual|huf|company|firm)$/i.test(l) && !TYPES.test(l));
            if (same) return same.replace(/(individual|huf|company|firm)$/i, '').trim();
        }
    }
    return '';
}"""


def read_user_name(page):
    """Best-effort taxpayer name from a signed-in page header, or "" when unsure.

    The AIS header shows "<NAME> <PAN>" in its profile dropdown; the e-Filing header shows
    the name above "Individual". Only a plausible name (letters, spaces, dots) is returned."""
    try:
        text = (page.evaluate(_HEADER_NAME_JS) or "").strip()
        text = re.sub(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b", "", text).strip()
        if _plausible_name(text) and not re.search(r"profile|login|logout|menu|call us|welcome", text, I):
            return text
    except PWError:
        pass
    for sel in (".header-profile button", ".header-profile", "[class*='user-name' i]",
                "[class*='username' i]", "[class*='profileName' i]"):
        loc = page.locator(sel).first
        if not _visible(loc):
            continue
        try:
            text = (loc.inner_text(timeout=2000) or "").strip()
        except PWError:
            continue
        text = re.sub(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b", "", text.splitlines()[0] if text else "").strip()
        if re.fullmatch(r"[A-Za-z][A-Za-z .']{2,99}", text) and not re.search(
                r"profile|login|logout|menu|call us|welcome", text, I):
            return text
    return ""


# ---------------------------------------------------------------------------
# AIS
# ---------------------------------------------------------------------------

AIS_TIS_BUTTON_RE = re.compile(r"Download AIS/TIS", I)
DIALOG_DOWNLOAD_RE = re.compile(r"^\s*download\s*$", I)


def open_hamburger(page, log):
    dismiss_logout_prompt(page, log)
    if _visible(page.locator("a#AIS, a#e-File, a#Services, a#Dashboard").first):
        return True
    for sel in ("#hamburgerOpen", "button[aria-label*='main menu' i]", "button[aria-label*='menu' i]",
                "[role='button'][aria-label*='menu' i]", ".hamburger", ".hamburger-menu"):
        btn = page.locator(sel).first
        if _visible(btn):
            log(f"  opening the menu ({sel})")
            try:
                btn.click()
            except PWError:
                pass
            page.wait_for_timeout(1000)
            menu = page.locator("a#AIS, a#e-File, a, button, [role='menuitem']").filter(
                has_text=re.compile(r"AIS|e-File|Services|Pending Actions|Dashboard", I)).first
            if _visible(menu):
                return True
    log(dump_controls(page))
    raise PortalStop("element_missing", "Could not open the e-Filing portal menu.")


AIS_HOST_RE = re.compile(r"ais\.insight\.gov\.in", I)


def _find_ais_tab(context, page):
    """The open tab showing the AIS site (newest first), or None."""
    for p in reversed(context.pages):
        try:
            if not p.is_closed() and AIS_HOST_RE.search(p.url):
                return p
        except PWError:
            continue
    return None


# AIS first loads /portal/access, which normally hands over to /complianceportal/... by itself
# within a few seconds. Sometimes it stays there instead and shows "It seems there is a network
# issue currently. Please navigate to AIS again, or try again after some time." with an "Ok" that
# closes the tab (runs #113-#128). That dialog is never clicked: the agent stops AIS as soon as
# it shows (fail fast), records the network calls the handover made (to find the cause), and the
# worker tries AIS once more after the filed returns.
AIS_ACCESS_RE = re.compile(r"ais\.insight\.gov\.in/portal/access", I)
AIS_ACCESS_FAIL_RE = re.compile(r"network issue|navigate to AIS again|try again after some time", I)
AIS_ACCESS_WAIT_MS = 20000       # the longest a normal handover is given (one with no message)


def open_ais_portal(context, page, log, assist=None):
    """e-Filing menu -> AIS. Returns the AIS tab (a new page on ais.insight.gov.in).

    If the menu or its AIS link is not where it used to be, `assist` (Claude) finds the way
    and code checks that an AIS tab opened. An AIS tab that stays on its access page is
    closed and PortalStop("ais_access") raised at once, with the handover's network calls."""
    net = _HandoverNetLog(context)
    try:
        return _open_ais_once(context, page, log, assist)
    except PortalStop as e:
        if e.code == "ais_access":
            log("  AIS handover network calls:\n" + net.report())
            for p in list(context.pages):
                if p is not page and not p.is_closed() and AIS_HOST_RE.search(p.url):
                    try:
                        p.close()
                    except PWError:
                        pass
        raise
    finally:
        net.stop()


class _HandoverNetLog:
    """Records the page and API calls made while AIS opens (both portals' hosts), so a failed
    handover shows which call failed and what it answered. Query strings are dropped and long
    token-like strings masked; the agent's redaction then removes PAN and name."""

    HOSTS = re.compile(r"(ais\.insight\.gov\.in|incometax\.gov\.in)", I)
    KINDS = {"document", "xhr", "fetch"}
    TOKEN_RE = re.compile(r"[A-Za-z0-9_\-.=+/]{24,}")

    def __init__(self, context):
        self.context, self.calls = context, []
        self._on_response = lambda r: self._add(r.request, response=r)
        self._on_failed = lambda q: self._add(q, failure=q.failure)
        context.on("response", self._on_response)
        context.on("requestfailed", self._on_failed)

    def _add(self, request, response=None, failure=None):
        try:
            if request.resource_type in self.KINDS and self.HOSTS.search(request.url):
                self.calls.append((request, response, failure))
        except PWError:
            pass

    def stop(self):
        for event, fn in (("response", self._on_response), ("requestfailed", self._on_failed)):
            try:
                self.context.remove_listener(event, fn)
            except Exception:  # noqa: BLE001 - best effort
                pass

    def _clean(self, text):
        return self.TOKEN_RE.sub("…", " ".join((text or "").split()))[:200]

    def report(self):
        if not self.calls:
            return "    (no calls recorded)"
        lines = []
        for request, response, failure in self.calls[-25:]:
            url = request.url.split("?")[0].split("#")[0]
            head = f"    {request.method} {url}"
            if failure is not None:
                lines.append(f"{head} -> FAILED ({failure})")
                continue
            status = response.status
            line = f"{head} -> {status}"
            if status >= 400 or request.resource_type in ("xhr", "fetch"):
                try:
                    body = self._clean(response.text())
                except Exception:  # noqa: BLE001 - body gone with the closed tab
                    body = ""
                if body and (status >= 400 or re.search(r"error|fail|invalid|expire|denied|limit|"
                                                        r"unauthori|session|retry|try again", body, I)):
                    line += f": {body}"
            lines.append(line)
        return "\n".join(lines)


def _open_ais_once(context, page, log, assist=None):
    log("Opening AIS from the e-Filing menu")
    try:
        open_hamburger(page, log)
        menu_error = None
    except PortalStop as e:
        menu_error = e
    ais_link = page.locator("a#AIS").first
    if menu_error or not _visible(ais_link):
        goal = ("Open the Annual Information Statement (AIS) from the e-Filing portal menu. It opens "
                "the AIS website (ais.insight.gov.in), usually in a new tab. If a popup asks to "
                "confirm going to AIS, confirm it.")
        if assist and assist(page, goal, lambda: _find_ais_tab(context, page) is not None):
            tab = _find_ais_tab(context, page)
            return _past_ais_intro(tab, log)
        log(dump_controls(page))
        raise menu_error or PortalStop("element_missing", "The AIS menu link is not visible.")

    tab = None
    try:
        with context.expect_page(timeout=20000) as new_page:
            ais_link.click(timeout=10000)
            # Optional "you will be redirected" confirmation.
            yes = page.get_by_role("button", name=re.compile(r"^yes$", I)).first
            try:
                yes.wait_for(state="visible", timeout=1500)
                log("  confirming the AIS redirect")
                _click(yes)
            except PWTimeout:
                pass
        tab = new_page.value
    except PWTimeout:
        if re.search(r"ais\.insight\.gov\.in", page.url, I):
            tab = page
    if tab is None:
        raise PortalStop("unexpected_screen", "The AIS tab did not open.")
    return _past_ais_intro(tab, log)


def _ais_tab_closed(label):
    return PortalStop("ais_access", f"The AIS tab closed itself{label} before the statement opened.")


def _past_ais_access(tab, log):
    """Wait for AIS to leave /portal/access on its own. Its dialog is never clicked: its "Ok"
    closes the tab. Raises PortalStop("ais_access") as soon as the "network issue" message
    shows (no point waiting it out), or after AIS_ACCESS_WAIT_MS with no handover."""
    if not AIS_ACCESS_RE.search(tab.url):
        return
    started = time.monotonic()
    while True:
        try:
            if tab.is_closed():
                raise _ais_tab_closed(" on its access page")
            if not AIS_ACCESS_RE.search(tab.url):
                break
            text = " ".join(_body_text(tab, 1000).split())
            if AIS_ACCESS_FAIL_RE.search(text):
                raise PortalStop("ais_access", f"AIS refused the handover after "
                                 f"{time.monotonic() - started:.0f} s; the screen shows: {text[-300:]}")
            if (time.monotonic() - started) * 1000 > AIS_ACCESS_WAIT_MS:
                raise PortalStop("ais_access", f"AIS stayed on its access page for {AIS_ACCESS_WAIT_MS // 1000} s; "
                                 f"the screen shows: {text[-300:] or '(nothing)'}")
            tab.wait_for_timeout(250)
        except PortalStop:
            raise
        except PWError:
            raise _ais_tab_closed(" on its access page")
    try:
        _settle(tab, 15000, 1500)
    except PWError:
        raise _ais_tab_closed("")
    log("  AIS access page passed: " + tab.url.split("?")[0])


def _past_ais_intro(tab, log):
    try:
        if AIS_ACCESS_RE.search(tab.url):
            tab.wait_for_load_state("domcontentloaded", timeout=15000)
        else:
            _settle(tab, 20000, 2000)
    except PWTimeout:
        pass
    except PWError:
        raise _ais_tab_closed("")
    log("AIS tab: " + tab.url.split("?")[0])
    _past_ais_access(tab, log)

    # First-time users see instruction / consent pages before the landing page.
    for _ in range(3):
        if _visible(tab.locator("button", has_text=AIS_TIS_BUTTON_RE).first):
            break
        cta = tab.locator("button, a[role='button']").filter(
            has_text=re.compile(r"proceed|continue|get started|i agree|accept|next|ok", I)).first
        if not _visible(cta):
            break
        label = (cta.text_content() or "").strip()[:40]
        log(f'  clicking "{label}" on an AIS intermediate page')
        try:
            cta.click(timeout=10000)
        except PWError:
            pass
        if tab.is_closed():
            raise _ais_tab_closed(f' after "{label}" was pressed')
        try:
            _settle(tab, 15000, 1500)
        except PWError:
            raise _ais_tab_closed(f' after "{label}" was pressed')
    return tab


# On the live portal the AIS page (reached from the e-Filing menu -> AIS) opens with two
# sub-tabs, "Instructions" and "AIS". "Instructions" (the default) only offers the current
# enabled year's "Download AIS/TIS". The financial-year dropdown and the per-year download
# live on the "AIS" sub-tab. The top navigation bar ALSO has an "AIS" item that just reloads
# Instructions, so each "AIS" control is tried (content-area ones first) until a year
# selector appears.
_TAG_NEXT_AIS_JS = """() => {
    const vis = (el) => { const r = el.getBoundingClientRect();
        return r.width > 1 && r.height > 1 && getComputedStyle(el).visibility !== 'hidden'; };
    const label = (el) => (el.innerText || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
    const inTopNav = (el) => !!el.closest('nav, header, [class*="navbar" i], [class*="topnav" i], [class*="main-menu" i]');
    document.querySelectorAll('[data-ais-pick]').forEach((e) => e.removeAttribute('data-ais-pick'));
    const cands = [...document.querySelectorAll('a, button, [role="tab"], [role="button"], li')]
        .filter((el) => vis(el) && !el.hasAttribute('data-ais-tried') && /^AIS$/i.test(label(el)));
    cands.sort((a, b) => (inTopNav(a) ? 1 : 0) - (inTopNav(b) ? 1 : 0));  // content tabs first
    if (!cands.length) return null;
    cands[0].setAttribute('data-ais-pick', '1');
    return label(cands[0]) + (inTopNav(cands[0]) ? ' (nav)' : ' (tab)');
}"""

_MARK_AIS_TRIED_JS = """() => {
    const e = document.querySelector('[data-ais-pick]');
    if (e) { e.removeAttribute('data-ais-pick'); e.setAttribute('data-ais-tried', '1'); }
}"""


def open_ais_statement(tab, log):
    """Switch to the AIS statement view (the 'AIS' sub-tab next to 'Instructions'), where the
    financial-year dropdown and the per-year download are. The default 'Instructions' view
    only offers the current year, so without this the agent can fetch one year only.

    Tries each 'AIS' tab/link (content-area ones first) and keeps the one that reveals a year
    selector. Returns True when a year selector is present; does not rely on the LLM.

    Uses the read-only `fy_controls_present` (never `find_fy_picker`, which CLICKS candidate
    triggers to probe for options) so this presence-check has no side effects -- otherwise a
    download button that happens to carry "F.Y. 20xx-yy" could be clicked here by accident."""
    if fy_controls_present(tab):
        return True
    # The 'AIS' tab right next to 'Instructions' is the one that leads to the year selector, and
    # its data takes a few seconds. Try it first and give it time; the other 'AIS' links (the
    # breadcrumb, the top menu, which goes back to Instructions) are only a fallback (run #95).
    if show_ais_tab(tab, log) and _wait_until(tab, lambda: fy_controls_present(tab), 6):
        log("  AIS statement view open; financial-year selector present")
        return True
    for _ in range(6):
        try:
            found = tab.evaluate(_TAG_NEXT_AIS_JS)
        except PWError:
            found = None
        if not found:
            break
        pick = tab.locator("[data-ais-pick='1']").first
        if _visible(pick):
            log(f"  opening the '{found}' view to reach the financial-year selector")
            try:
                pick.click(timeout=8000)
            except PWError:
                pass
        try:
            tab.evaluate(_MARK_AIS_TRIED_JS)        # don't click the same control twice
        except PWError:
            pass
        # The year selector appears a moment after the right view opens: poll for it, rather than
        # waiting for network idle. The AIS SPA long-polls, so network never goes idle and the old
        # _settle burned ~12 s on every candidate (run #109). Give the content tab the most time;
        # the top-menu 'AIS' link goes back to Instructions and is only a quick fallback.
        if _wait_until(tab, lambda: fy_controls_present(tab), 8 if "(tab)" in str(found) else 3, step_ms=250):
            log("  AIS statement view open; financial-year selector present")
            return True
    return False


def _wait_until(page, ready, seconds, step_ms=400):
    """Poll ready() until it is true or `seconds` pass. Returns its last result."""
    deadline = time.time() + seconds
    while True:
        ok = ready()
        if ok or time.time() > deadline:
            return ok
        page.wait_for_timeout(step_ms)


# After a download the portal can leave its popup (the "Download AIS related documents" dialog,
# a message box) and a dark backdrop over the page; they swallow clicks on the year dropdown.
_POPUP_JS_SHOWN = """
    const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
    const shown = (el) => {
        const r = el.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) return false;
        for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
            const st = getComputedStyle(e);
            if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity) < 0.05) return false;
        }
        return true;
    };
    const d = (el) => '<' + el.tagName.toLowerCase() + (el.id ? '#' + el.id : '')
        + (el.getAttribute('class') ? '.' + String(el.getAttribute('class')).trim().split(/\\s+/).slice(0, 3).join('.') : '') + '>';
"""

# What covers the centre of year trigger `i` (null when the dropdown itself would get the click).
_COVERING_JS = "(i) => {" + _POPUP_JS_SHOWN + """
    const t = document.querySelector('[data-fy-trigger="' + i + '"]');
    if (!t) return null;
    const r = t.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    if (!hit || hit === t || t.contains(hit) || hit.contains(t)) return null;
    const box = hit.closest('[role="dialog"], [aria-modal="true"], .modal, mat-dialog-container, .cdk-overlay-pane, .p-dialog');
    return d(hit) + (box && box !== hit ? ' inside ' + d(box) : '') + ' ' + norm(hit.innerText).slice(0, 80);
}"""

# The Close / Cancel / x control of a popup that is on screen.
_TAG_POPUP_CLOSE_JS = "() => {" + _POPUP_JS_SHOWN + """
    document.querySelectorAll('[data-popup-close]').forEach((e) => e.removeAttribute('data-popup-close'));
    const boxes = [...document.querySelectorAll('[role="dialog"], [aria-modal="true"], .modal, .modal-dialog, '
        + '.modal-content, mat-dialog-container, .cdk-overlay-pane, .p-dialog, .swal2-popup, [class*="popup" i]')].filter(shown);
    for (const box of boxes) {
        const ctl = [...box.querySelectorAll('button, a, [role="button"], img, i, span, mat-icon, svg')].filter(shown)
            .find((el) => {
                const t = norm(el.innerText || el.textContent);
                const s = [el.getAttribute('aria-label'), el.getAttribute('title'), el.getAttribute('class'),
                           el.getAttribute('src'), t].filter(Boolean).join(' ').toLowerCase();
                return /^(×|✕|✖|x|close|cancel|ok|okay|done)$/i.test(t) || /(^|[^a-z])close([^a-z]|$)|btn-close|cancel|dismiss/.test(s);
            });
        if (ctl) {
            ctl.setAttribute('data-popup-close', '1');
            return (norm(ctl.innerText || ctl.textContent) || ctl.getAttribute('aria-label') || ctl.getAttribute('title') || d(ctl)).slice(0, 40);
        }
    }
    return null;
}"""


def _covering(tab, trigger_index):
    try:
        return tab.evaluate(_COVERING_JS, trigger_index)
    except PWError:
        return None


def dismiss_popups(tab, log, rounds=3):
    """Close what a download left over the page: Escape, then the popup's own Close / Cancel / x
    control. Returns how many popups were closed."""
    closed = 0
    for _ in range(rounds):
        try:
            tab.keyboard.press("Escape")
            tab.wait_for_timeout(500)
        except PWError:
            pass
        try:
            label = tab.evaluate(_TAG_POPUP_CLOSE_JS)
        except PWError:
            label = None
        if not label:
            break
        log(f"  closing a popup left on the page ('{label}')")
        ctl = tab.locator("[data-popup-close='1']").first
        try:
            ctl.click(timeout=5000)
        except PWError:
            try:
                ctl.click(timeout=5000, force=True)
            except PWError:
                break
        closed += 1
        tab.wait_for_timeout(800)
    return closed


# The AIS statement view (where the year dropdown is) has no single "Download AIS/TIS" button.
# It shows two cards, "Taxpayer Information Summary (TIS)" and "Annual Information Statement
# (AIS - Form 168)" (older years: "(AIS)"). The AIS card carries several small icons: a share /
# upload icon, a download icon and an info bulb, and they are not necessarily <button>s. Rather
# than guess which icon is the download, the agent tags every clickable icon on the AIS card
# (download-named or bottom-right first), clicks them one at a time and keeps the one that
# actually starts the download, opens the download dialog / format menu or asks for the CAPTCHA.
_TAG_AIS_CARD_JS = """() => {
    const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
    const shown = (el) => {
        const r = el.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) return false;
        for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
            const st = getComputedStyle(e);
            if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity) < 0.05) return false;
        }
        return true;
    };
    document.querySelectorAll('[data-ais-cand]').forEach((e) => e.removeAttribute('data-ais-cand'));
    // The AIS card's title (not the page heading "AIS - Annual Information Statement", not the
    // download dialog's "... - PDF / - JSON" rows, not the TIS card).
    const titles = [...document.querySelectorAll('div, span, h1, h2, h3, h4, h5, h6, p, a, strong, b, label')]
        .filter((el) => {
            const t = norm(el.innerText || el.textContent);
            return t.length <= 60 && /annual information statement/i.test(t) && /\\(\\s*AIS\\b|form\\s*\\d/i.test(t)
                && !/\\b(pdf|json|csv)\\b|utility|download|taxpayer information summary/i.test(t) && shown(el);
        });
    if (!titles.length) return null;
    const title = titles.find((t) => !titles.some((o) => o !== t && t.contains(o))) || titles[0];
    // The card: the largest ancestor of the title that does not also hold the TIS card.
    let card = title;
    for (let i = 0; i < 8 && card.parentElement && card.parentElement !== document.body; i++) {
        const t = norm(card.parentElement.innerText || '');
        if (/taxpayer information summary/i.test(t) || t.length > 160) break;
        card = card.parentElement;
    }
    const SVG_INNER = ['path', 'g', 'use', 'circle', 'rect', 'line', 'polyline', 'polygon', 'ellipse',
                       'defs', 'title', 'symbol', 'mask', 'clippath', 'lineargradient', 'stop'];
    const sig = (el) => {
        const parts = [el.getAttribute('aria-label'), el.getAttribute('title'), el.getAttribute('class'),
                       el.getAttribute('mattooltip'), el.getAttribute('ngbtooltip'), el.getAttribute('data-original-title'),
                       el.getAttribute('src'), norm(el.textContent).slice(0, 60)];
        el.querySelectorAll('*').forEach((e) => parts.push(e.getAttribute('class'), e.getAttribute('href'),
                                                           e.getAttribute('xlink:href'), e.getAttribute('src')));
        return parts.filter(Boolean).join(' ').toLowerCase();
    };
    const iconish = (el) => {
        const tag = el.tagName.toLowerCase();
        if (SVG_INNER.includes(tag) || el === card || el.contains(title) || !shown(el)) return false;
        const r = el.getBoundingClientRect();
        if (r.width > 90 || r.height > 90) return false;
        if (el.matches('button, a, [role="button"], [role="link"], [onclick], [tabindex], input[type="button"], input[type="image"]')) return true;
        if (['svg', 'img', 'i', 'mat-icon', 'em'].includes(tag)) return true;
        return getComputedStyle(el).cursor === 'pointer'
            && !(el.parentElement && getComputedStyle(el.parentElement).cursor === 'pointer');
    };
    let cands = [...card.querySelectorAll('*')].filter(iconish);
    cands = cands.filter((el) => !cands.some((o) => o !== el && o.contains(el)));   // outermost only
    const isDl = (el) => (/download|save_alt|arrow-down|arrow_down|arrowdown/.test(sig(el)) ? 1 : 0);
    const isOther = (el) => (/upload|share|feedback|info|help|tooltip|bulb|idea|print|email|view/.test(sig(el)) ? 1 : 0);
    const box = (el) => el.getBoundingClientRect();
    cands.sort((a, b) => (isDl(b) - isDl(a)) || (isOther(a) - isOther(b))
        || (Math.round(box(b).top / 10) - Math.round(box(a).top / 10)) || (box(b).left - box(a).left));
    const fresh = cands.filter((el) => !el.hasAttribute('data-ais-cand-tried'));
    fresh.forEach((el, i) => el.setAttribute('data-ais-cand', String(i)));
    const desc = (el) => {
        const r = box(el), cls = (el.getAttribute('class') || '').trim().split(/\\s+/).filter(Boolean).slice(0, 3).join('.');
        const lab = el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('mattooltip')
            || norm(el.textContent).slice(0, 20);
        return '<' + el.tagName.toLowerCase() + (cls ? '.' + cls : '') + (lab ? ' "' + lab + '"' : '') + '> at x='
            + Math.round(r.left) + ' y=' + Math.round(r.top) + ' (' + Math.round(r.width) + 'x' + Math.round(r.height) + ')';
    };
    // The card's markup in short (tags, classes, icon names, sizes), logged when nothing works.
    const lines = [];
    const walk = (el, depth) => {
        const tag = el.tagName.toLowerCase();
        if (lines.length >= 70 || (SVG_INNER.includes(tag) && tag !== 'use')) return;
        const r = el.getBoundingClientRect(), st = getComputedStyle(el);
        const own = norm([...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ')).slice(0, 40);
        const attrs = ['role', 'aria-label', 'title', 'mattooltip', 'href', 'xlink:href', 'src', 'type']
            .map((a) => (el.getAttribute(a) ? a + '="' + String(el.getAttribute(a)).slice(0, 40) + '"' : ''))
            .filter(Boolean).join(' ');
        const cls = (el.getAttribute('class') || '').trim().slice(0, 50);
        lines.push('  '.repeat(depth) + '<' + tag + (cls ? ' class="' + cls + '"' : '') + (attrs ? ' ' + attrs : '')
            + (el.hasAttribute('onclick') ? ' onclick' : '') + '> ' + own + ' [' + Math.round(r.width) + 'x'
            + Math.round(r.height) + (st.cursor === 'pointer' ? ' pointer' : '') + ']');
        [...el.children].forEach((c) => walk(c, depth + 1));
    };
    walk(card, 0);
    return { title: norm(title.innerText || title.textContent).slice(0, 60),
             cands: fresh.map((el, i) => ({ i, desc: desc(el) })), skeleton: lines.join('\\n') };
}"""

# A small menu / popup of formats that the card's download icon may open instead of the
# full dialog: find the option for `fmt` (e.g. JSON) that was not on screen before the click.
_FMT_JS_COMMON = """
    const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
    const shown = (el) => {
        const r = el.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) return false;
        for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
            const st = getComputedStyle(e);
            if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity) < 0.05) return false;
        }
        return true;
    };
    const re = new RegExp('(^|[^a-z])' + fmt.toLowerCase() + '([^a-z]|$)');
    const SEL = 'button, a, li, label, [role="menuitem"], [role="option"], [role="radio"], [role="button"], '
              + 'input[type="radio"], span, div, p';
    const text = (el) => norm(el.innerText || el.value || el.getAttribute('aria-label') || '');
    const matches = (el) => {
        const t = text(el);
        return !!t && t.length <= 80 && re.test(t.toLowerCase())
            && !/taxpayer information summary|\\(tis\\)/i.test(t) && shown(el);
    };
"""

_MARK_PRE_FMT_JS = "(fmt) => {" + _FMT_JS_COMMON + """
    document.querySelectorAll('[data-pre-fmt]').forEach((e) => e.removeAttribute('data-pre-fmt'));
    document.querySelectorAll(SEL).forEach((el) => { if (matches(el)) el.setAttribute('data-pre-fmt', '1'); });
}"""

_TAG_FMT_OPTION_JS = "(fmt) => {" + _FMT_JS_COMMON + """
    document.querySelectorAll('[data-fmt-opt]').forEach((e) => e.removeAttribute('data-fmt-opt'));
    const c = [...document.querySelectorAll(SEL)].filter((el) => !el.hasAttribute('data-pre-fmt') && matches(el));
    const inner = c.filter((el) => !c.some((o) => o !== el && el.contains(o)));
    if (!inner.length) return null;
    let el = inner[0];
    const cl = el.closest('button, a, label, li, [role="menuitem"], [role="option"], [role="radio"], [role="button"]');
    if (cl && text(cl).length <= 80) el = cl;
    el.setAttribute('data-fmt-opt', '1');
    return text(el).slice(0, 60) || el.tagName.toLowerCase();
}"""

# The format menu's chosen row may carry its own download control (an icon or button beside
# the label) and clicking the label does nothing (run #117, FY 2024-25). Tag the control
# nearest the chosen option: inside the option's row first, then one level further out.
_TAG_FMT_ACTION_JS = "(fmt) => {" + _FMT_JS_COMMON + """
    document.querySelectorAll('[data-fmt-act]').forEach((e) => e.removeAttribute('data-fmt-act'));
    const opt = document.querySelector('[data-fmt-opt="1"]');
    if (!opt) return null;
    const CLICK = 'button, a, img, svg, i, mat-icon, [role="button"], [onclick], [class*="download" i], [class*="icon" i]';
    const cls = (el) => (typeof el.className === 'string' ? el.className : (el.className && el.className.baseVal) || '');
    const label = (el) => text(el) + ' ' + (el.getAttribute('title') || '') + ' ' + (el.getAttribute('aria-label') || '');
    const good = (el) => el !== opt && !el.contains(opt) && shown(el)
        && !re.test(text(el).toLowerCase())                       // not the format label itself
        && !/taxpayer information summary|\\(tis\\)|share|upload|feedback|info|help|close|cancel/i.test(label(el) + ' ' + cls(el));
    const isOtherFmt = (e) => e !== opt && !e.contains(opt) && !opt.contains(e) && /\\b(pdf|json|csv)\\b/i.test(text(e));
    // The chosen row itself first, then up to two levels out -- but never a scope that also
    // holds another format's row (that control would be for the other format).
    for (let scope = opt, up = 0; scope && up < 3; scope = scope.parentElement, up++) {
        if (up && [...scope.querySelectorAll('li, [role="menuitem"], [role="option"], label, div')].some(isOtherFmt)) break;
        const c = [...scope.querySelectorAll(CLICK)].filter(good)
            .filter((e) => !c_parent_of_other(e));
        if (c.length) {
            const pick = c.find((e) => /download|proceed|generate/i.test(label(e) + ' ' + cls(e))) || c[c.length - 1];
            pick.setAttribute('data-fmt-act', '1');
            return (pick.tagName.toLowerCase() + ' ' + label(pick).trim()).trim().slice(0, 60);
        }
    }
    return null;
    function c_parent_of_other(e) { return [...e.querySelectorAll('*')].some(isOtherFmt); }
}"""

_CARD_EFFECTS = {"download": "started the download", "page": "opened a new tab", "captcha": "asked for the CAPTCHA",
                 "dialog": "opened the download dialog", "options": "opened a menu of file formats"}


def _ais_card(tab):
    try:
        return tab.evaluate(_TAG_AIS_CARD_JS)
    except PWError:
        return None


def _fmt_option(tab, fmt):
    try:
        return tab.evaluate(_TAG_FMT_OPTION_JS, fmt)
    except PWError:
        return None


def _card_click_effect(tab, fmt, downloads, pages, n_pages, find_row, timeout_s=7):
    """What a click on an AIS card control did, as a key of _CARD_EFFECTS, or None."""
    end = time.time() + timeout_s
    while time.time() < end:
        if downloads:
            return "download"
        if len(pages) > n_pages:
            return "page"
        if first_visible(tab, CAPTCHA_INPUTS) is not None:
            return "captcha"
        if _shown(find_row()):
            return "dialog"
        if _fmt_option(tab, fmt) is not None:
            return "options"
        tab.wait_for_timeout(400)
    return None


def _undo_card_click(tab, pages, n_pages):
    """Close whatever a wrong control opened (a tab, a tooltip, the feedback upload popup)."""
    for p in pages[n_pages:]:
        try:
            p.close()
        except PWError:
            pass
    del pages[n_pages:]
    try:
        tab.keyboard.press("Escape")
        tab.wait_for_timeout(600)
    except PWError:
        pass
    close_dialog(tab)


def _open_ais_card_download(tab, fmt, log, downloads, pages, find_row):
    """Statement view: click the AIS card's controls until one starts the download, opens the
    download dialog or a format menu, or asks for the CAPTCHA. Returns (effect, locator of that
    control), or (None, None) when the card is not on the page or nothing worked -- in the
    latter case the card's markup is logged so the right control can be pinned."""
    try:
        tab.evaluate("() => document.querySelectorAll('[data-ais-cand-tried], [data-ais-dl]')"
                     ".forEach((e) => { e.removeAttribute('data-ais-cand-tried'); e.removeAttribute('data-ais-dl'); })")
    except PWError:
        pass
    card = _ais_card(tab)
    if not card:
        return None, None
    skeleton = card.get("skeleton") or ""
    log(f"  AIS statement view: trying the controls on the '{card['title']}' card")
    tried = []
    no_chooser = lambda chooser: None          # an upload icon must not open a native file dialog
    tab.on("filechooser", no_chooser)
    try:
        try:
            tab.evaluate(_MARK_PRE_FMT_JS, fmt)
        except PWError:
            pass
        for attempt in range(6):
            if attempt:
                card = _ais_card(tab)
            cands = (card or {}).get("cands") or []
            if not cands:
                break
            c = cands[0]
            loc = tab.locator(f"[data-ais-cand='{c['i']}']").first
            try:
                loc.evaluate("(e) => e.setAttribute('data-ais-cand-tried', '1')")
            except PWError:
                pass
            n_pages = len(pages)
            log(f"  clicking {c['desc']}")
            try:
                loc.click(timeout=5000)
            except PWError:
                try:
                    loc.click(timeout=5000, force=True)
                except PWError as e:
                    tried.append(f"{c['desc']}: could not be clicked ({_short(e)})")
                    continue
            effect = _card_click_effect(tab, fmt, downloads, pages, n_pages, find_row)
            if effect:
                log(f"  that worked: it {_CARD_EFFECTS[effect]}")
                try:
                    loc.evaluate("(e) => e.setAttribute('data-ais-dl', '1')")
                except PWError:
                    pass
                return effect, tab.locator("[data-ais-dl='1']").first
            tried.append(f"{c['desc']}: nothing happened")
            _undo_card_click(tab, pages, n_pages)
    finally:
        tab.remove_listener("filechooser", no_chooser)
    log("  no control on the AIS card started the download. What each one did:\n  "
        + "\n  ".join(tried or ["(the card has no clickable controls)"]))
    log("  AIS card markup, to pin the download control:\n" + skeleton)
    return None, None


def _choose_fmt_option(tab, fmt, log):
    """The card's download icon opened a small menu of formats: choose `fmt`, and press the
    Download / Proceed button when the choice is a radio button."""
    label = _fmt_option(tab, fmt)
    if label is None:
        return False
    opt = tab.locator("[data-fmt-opt='1']").first
    try:
        kind = opt.evaluate("(e) => [e.tagName, e.getAttribute('role') || '', e.type || '', "
                            "(e.querySelector('input') || {}).type || ''].join(' ').toLowerCase()")
    except PWError:
        kind = ""
    log(f"  choosing '{label}'")
    _click(opt)
    tab.wait_for_timeout(1000)
    if re.search(r"radio|checkbox|label|option", kind) and first_visible(tab, CAPTCHA_INPUTS) is None:
        confirm = tab.get_by_role("button", name=re.compile(r"^\s*(download|proceed|submit|ok|continue|generate)\b", I))
        try:
            count = confirm.count()
        except PWError:
            count = 0
        for i in range(count - 1, -1, -1):
            b = confirm.nth(i)
            if _shown(b):
                log("  pressing " + ((b.text_content() or "").strip()[:30] or "the confirm button"))
                _click(b)
                break
    return True


def _fmt_option_retry(tab, fmt, log):
    """No file after choosing a format in the card's menu: press the download control beside
    the chosen option, or (none found) choose the option again."""
    try:
        what = tab.evaluate(_TAG_FMT_ACTION_JS, fmt)
    except PWError:
        what = None
    if what:
        log(f"  no file yet; pressing the control beside the {fmt} option: <{what}>")
        _click(tab.locator("[data-fmt-act='1']").first)
        return
    log(f"  no file yet and no control beside the {fmt} option; choosing it again")
    _choose_fmt_option(tab, fmt, log)


OPTIONS_RECLICK_AFTER_S = 8      # format-menu path: retry quickly...
OPTIONS_GIVE_UP_S = 30           # ...and give up on the year instead of waiting 3 min (run #117)


def download_ais(tab, fmt, log, fy=None, ask_captcha=None, captcha_tries=3, assist=None):
    """Open 'Download AIS/TIS', click the AIS <fmt> row's Download and return the Download.

    The dialog is always opened with its button first: the portal keeps the dialog in the
    page while hidden (faded out), and a click on a row of the hidden dialog does nothing.
    The JSON download asks for a CAPTCHA. The agent never reads it: ask_captcha(png) shows
    the image to a person (the app's "Needs you" inbox) and returns what they typed; the
    agent types it and presses Proceed once. Without ask_captcha a person types it in the
    Chrome window. If no CAPTCHA and no file appear, Download is pressed once more.
    If the dialog button or the AIS row is not found, `assist` (Claude) finds it.
    The caller saves the file."""
    log(f"Downloading AIS ({fmt})" + (f" for F.Y. {fy}" if fy else ""))
    # No \\b after fmt: Playwright joins element texts without spaces ("...(AIS) - JSONDownload").
    row_re = re.compile(rf"(\(AIS\)|Annual Information Statement).{{0,40}}{fmt}", I | re.S)
    action_re = re.compile(r"download|request", I)

    def find_row():
        return tab.locator("div, li, tr", has_text=row_re, has=tab.get_by_role("button", name=action_re)).last

    downloads, pages = [], []
    on_download = lambda d: downloads.append(d)
    on_page = lambda p: pages.append(p)
    tab.on("download", on_download)
    tab.context.on("page", on_page)
    try:
        # Let the AIS page finish loading its data first (clicking too early does nothing).
        _settle(tab, 20000, 2500)
        effect = None     # what the AIS card's control opened (statement view only)
        if _shown(find_row()):
            # The dialog is still open from this year's previous file (the JSON before the PDF).
            log("  the download dialog is still open")
            effect = "dialog"
            opener = next((loc for loc in (tab.locator("[data-ais-dl='1']").first,
                                           tab.locator("button", has_text=AIS_TIS_BUTTON_RE).first) if _visible(loc)), None)
        else:
            # Wait for whichever view the page is on: the Instructions view's "Download AIS/TIS"
            # button, or the statement view's AIS card. Waiting only for the button cost 20 s
            # per year on the statement view, which never shows it.
            button_loc = tab.locator("button", has_text=AIS_TIS_BUTTON_RE).first
            deadline = time.time() + 20
            card_seen = False
            while not _visible(button_loc) and time.time() < deadline:
                if _ais_card(tab):
                    card_seen = True
                    break
                tab.wait_for_timeout(250)
            opener = button_loc if _visible(button_loc) else None
            if opener is None:
                # Statement view (reached for every year once the year dropdown is used): no single
                # "Download AIS/TIS" button. Try the AIS card's own icons until one opens the download.
                effect, opener = _open_ais_card_download(tab, fmt, log, downloads, pages, find_row)
                if card_seen and opener is None and effect is None:
                    # Not the statement view after all: give the button the rest of the wait.
                    try:
                        button_loc.wait_for(state="visible", timeout=max(1, deadline - time.time()) * 1000)
                        opener = button_loc
                    except PWTimeout:
                        pass
        if opener is None and effect is None:
            goal = ("Open the dialog that lists the AIS files to download as PDF or JSON. It used to "
                    "be the button 'Download AIS/TIS (F.Y. ...)'.")
            if not (assist and assist(tab, goal, lambda: _shown(find_row()))):
                log(dump_controls(tab))
                raise PortalStop("element_missing", '"Download AIS/TIS" button not found on the AIS page.')
        elif effect is None:
            log("  opening the Download AIS/TIS dialog")
            _click(opener)
            try:
                tab.get_by_role("button", name=DIALOG_DOWNLOAD_RE).first.wait_for(state="visible", timeout=10000)
            except PWTimeout:
                pass
            tab.wait_for_timeout(1500)
        if effect in (None, "dialog"):
            offers = _ais_dialog_rows(tab)
            if offers:
                log("  the dialog offers: " + " | ".join(offers))

        button = None
        if effect in ("download", "page", "captcha"):
            pass                                   # the file (or its CAPTCHA) is already on the way
        elif effect == "options" and _choose_fmt_option(tab, fmt, log):
            pass
        elif not _visible(row := find_row()):
            goal = (f"Click the Download button for the Annual Information Statement (AIS) {fmt} file"
                    + (" (the JSON for the AIS Utility, not the PDF)" if fmt == "JSON" else "")
                    + ". Do not choose the Taxpayer Information Summary (TIS).")
            started = lambda: bool(downloads) or first_visible(tab, CAPTCHA_INPUTS) is not None
            if not (assist and assist(tab, goal, started)):
                log(dump_controls(tab))
                raise PortalStop("download_missing", f"The Download AIS/TIS dialog has no AIS {fmt} row.")
        else:
            button = row.get_by_role("button", name=re.compile(r"download", I)).first
            if not _visible(button):
                req = row.get_by_role("button", name=re.compile(r"request", I)).first
                if _visible(req):
                    _click(req)
                    tab.wait_for_timeout(1000)
                    _confirm_ok(tab, log)
                    close_dialog(tab)
                    raise PortalStop("ais_requested", f"The portal prepares AIS {fmt} on request. It has "
                                     "been requested; fetch again in a little while.")
                raise PortalStop("download_missing", f"No Download button in the AIS {fmt} row.")
            try:
                log("  row: " + re.sub(r"\s+", " ", row.inner_text(timeout=2000))[:120])
            except PWError:
                pass
            log(f"  clicking AIS {fmt} Download (the portal can take a minute or two)")
            _click(button)
        def reclick():
            nonlocal button
            if not _visible(button) and opener is not None:
                _click(opener)
                tab.wait_for_timeout(2000)
                button = find_row().get_by_role("button", name=re.compile(r"download", I)).first
            if _visible(button):
                log(f"  clicking AIS {fmt} Download again")
                _click(button)

        # Never re-click a control the LLM chose; re-click the fixed button only.
        wait = {}
        if effect == "options":
            # The format menu: when the choice starts nothing, a retry either works within
            # seconds or not at all -- the slow 3-min wait is only for a file being built.
            reclick = lambda: _fmt_option_retry(tab, fmt, log)
            wait = {"reclick_after_s": OPTIONS_RECLICK_AFTER_S, "give_up_s": OPTIONS_GIVE_UP_S}
        elif button is None:
            reclick = None
        dl = await_download(tab, log, downloads, pages, ask_captcha=ask_captcha, captcha_tries=captcha_tries,
                            timeout_s=AIS_DOWNLOAD_TIMEOUT_MS / 1000, reclick=reclick, fmt=fmt, **wait)
        if dl is not None:
            return dl
        log(dump_controls(tab))
        if wait:
            raise PortalStop("ais_format_menu", f"The AIS {fmt} option in the card's format menu started no "
                             f"download within {OPTIONS_GIVE_UP_S} s (the controls are in the run log).")
        raise PortalStop("download_missing", "The AIS download did not start within 3 minutes.")
    finally:
        tab.remove_listener("download", on_download)
        tab.context.remove_listener("page", on_page)


DOWNLOAD_ERROR_RE = re.compile(r"Unable to (generate|download|process)[^.\n]{0,120}\.?(?:\s*Please[^.\n]{0,120}\.?)?", I)
# A large AIS is not downloaded at once: the portal queues it and delivers it later under
# "Activity History" ("...request has been submitted successfully (Reference ID: ...). The
# requested file will be available shortly under Activity History."). Waiting for an immediate
# download is pointless; the agent reports it with the reference id instead (run #101).
DOWNLOAD_QUEUED_RE = re.compile(
    r"(?:request has been submitted successfully|will be available shortly under Activity History|"
    r"Since the file is large)[^.\n]{0,160}(?:Reference ID\s*:?\s*(\d+))?", I)
REFERENCE_ID_RE = re.compile(r"Reference ID\s*:?\s*(\d+)", I)


def download_error(tab, fmt=None):
    """The portal's refusal message for a download (shown in the download dialog), or None.

    `fmt` is the format being fetched now ("PDF"/"JSON"): a message about the OTHER format is
    ignored, so a stale "Unable to generate PDF... too large" left in the dialog is not mistaken
    for a refusal of the JSON being fetched as a fallback (run #105)."""
    m = DOWNLOAD_ERROR_RE.search(_body_text(tab, 1000))
    if not m:
        return None
    msg = re.sub(r"\s+", " ", m.group(0)).strip()
    other = {"JSON": "PDF", "PDF": "JSON"}.get((fmt or "").upper())
    if other and re.search(rf"\b{other}\b", msg, I) and not re.search(rf"\b{fmt}\b", msg, I):
        return None                                # this error is about the other format
    return msg


def download_queued(tab):
    """(message, reference id) when the portal queued a large file for later delivery under
    Activity History instead of downloading it now; (None, None) otherwise."""
    text = _body_text(tab, 1500)
    m = DOWNLOAD_QUEUED_RE.search(text)
    if not m:
        return None, None
    ref = REFERENCE_ID_RE.search(text)
    return re.sub(r"\s+", " ", m.group(0)).strip(), (ref.group(1) if ref else None)


def await_download(tab, log, downloads, pages, *, ask_captcha=None, captcha_tries=3, timeout_s=180,
                   reclick=None, fmt=None, reclick_after_s=25, give_up_s=None):
    """After a download click: wait for the file. A CAPTCHA goes to a person (ask_captcha) and
    is entered with ONE press of Proceed per answer; a plain OK confirmation is accepted;
    with no CAPTCHA and no file after `reclick_after_s` (25 s), reclick() is called once.
    give_up_s: return None that early when no CAPTCHA, file or portal message has shown (a
    click that starts nothing). Returns the Download or None on timeout."""
    started = time.time()
    reclicked = reclick is None
    captcha_seen = told_window = False
    answers = 0
    while time.time() - started < timeout_s:
        tab.wait_for_timeout(1000)
        if downloads:
            return downloads.pop(0)
        for p in pages:              # some portals open the file in a new tab instead
            try:
                if not p.is_closed():
                    log("  the portal opened a new tab: " + p.url.split("?")[0])
            except PWError:
                pass
        pages.clear()

        # The portal can refuse the file outright, e.g. "Unable to generate PDF as data is too
        # large. Please go via AIS Utility." (run #100). It is shown in the open download dialog
        # (reopened per year, so no stale message carries over); waiting the full 3 minutes and
        # clicking again never helps. No download has started here (checked above), so raise.
        # A CAPTCHA in progress takes precedence: only treat a refusal/queued message as final
        # when no CAPTCHA box is up (so a stale PDF 'too large' message left over from a failed
        # PDF attempt is not mistaken for a refusal of the JSON being fetched as a fallback).
        if first_visible(tab, CAPTCHA_INPUTS) is None:
            error = download_error(tab, fmt)
            if error:
                log(f"  the portal says: {error}")
                too_large = re.search(r"too large", error, I)
                raise PortalStop("ais_pdf_too_large" if too_large else "download_refused",
                                 f"The portal refused the download: \"{error}\""
                                 + (" Only the JSON (for the AIS Utility) is offered for this year." if too_large else ""))

            queued, ref = download_queued(tab)
            if queued:
                log(f"  the portal queued the file for later: {queued}")
                raise PortalStop("ais_queued",
                                 "The AIS is too large to download at once; the portal queued it for later delivery"
                                 + (f" (Reference ID {ref})" if ref else "")
                                 + " under 'Activity History'. Fetch it again shortly, or open it with the AIS Utility.")

        box = first_visible(tab, CAPTCHA_INPUTS)
        if box is not None:
            captcha_seen = True
            if ask_captcha is None:
                if not told_window:
                    told_window = True
                    log("  the portal shows a CAPTCHA: type it in the Chrome window and press Proceed")
                continue
            if answers >= captcha_tries:
                raise PortalStop("captcha_rejected", f"The portal rejected the CAPTCHA {answers} times.")
            answers += 1
            log(f"  the portal shows a CAPTCHA{' again (the last answer was rejected)' if answers > 1 else ''}")
            answer = ask_captcha(captcha_image(tab, box))
            if not answer:
                raise PortalStop("captcha_needed", "No CAPTCHA answer was given.")
            box = first_visible(tab, CAPTCHA_INPUTS) or box
            old_src = _captcha_src(tab, box)
            box.fill("")
            box.fill(answer.strip())
            proceed = _captcha_submit_button(tab, box)
            if proceed is None:
                raise PortalStop("captcha_needed", "Found the CAPTCHA box but no Proceed button.")
            log("  entering the CAPTCHA and pressing Proceed once")
            _click(proceed)
            _wait_captcha_result(tab, box, old_src, downloads)
            started = time.time()        # the file is built after the CAPTCHA is accepted
            continue

        _confirm_ok(tab, log)
        waited = time.time() - started
        if not reclicked and not captcha_seen and waited > reclick_after_s:
            reclicked = True
            log(f"  no file after {reclick_after_s} s; the screen shows: " + _short(_body_text(tab, 2000)[-300:]))
            reclick()
        elif give_up_s and not captcha_seen and waited > give_up_s:
            log(f"  still no file after {give_up_s} s; giving up on this download")
            return None
    return None


# ---------------------------------------------------------------- Activity History
# A large AIS JSON is not downloaded at once: the portal queues it ("Since the file is large,
# your download request has been submitted successfully (Reference ID: ...)") and lists it
# under Activity History on the AIS site, with a Download control once it is ready (run #146).
ACTIVITY_HISTORY_RE = re.compile(r"^\s*Activity History\s*$", I)
ACTIVITY_ROWS = "tr, mat-row, [role='row']"
ACTIVITY_DOWNLOAD = ("button, a, mat-icon, img, i, span, [role='button'], [title*='download' i], "
                     "[alt*='download' i], [aria-label*='download' i], [mattooltip*='download' i], "
                     "[ng-reflect-message*='download' i]")
ACTIVITY_LOAD_S = 15
ACTIVITY_DOWNLOAD_TIMEOUT_S = 90


def open_activity_history(tab, log, assist=None):
    """Open the AIS site's Activity History (where queued downloads are delivered)."""
    close_dialog(tab)
    for loc in (tab.get_by_role("link", name=ACTIVITY_HISTORY_RE), tab.get_by_role("tab", name=ACTIVITY_HISTORY_RE),
                tab.get_by_role("button", name=ACTIVITY_HISTORY_RE), tab.get_by_role("menuitem", name=ACTIVITY_HISTORY_RE),
                tab.get_by_text(ACTIVITY_HISTORY_RE)):
        el = loc.first
        if _visible(el):
            log("  opening Activity History")
            _click(el)
            break
    else:
        opened = assist and assist(
            tab, "Open 'Activity History' on the AIS site: the list of earlier download requests with their "
                 "Reference IDs. Do not download anything.",
            lambda: _visible(tab.get_by_text(re.compile(r"Reference ID|Request(ed)? (ID|on|date)", I)).first))
        if not opened:
            log(dump_controls(tab))
            raise PortalStop("ais_queued", "Could not find Activity History on the AIS site "
                             "(the controls are in the run log).")
    _wait_until(tab, lambda: tab.locator(ACTIVITY_ROWS).count() > 1, ACTIVITY_LOAD_S)
    _settle(tab, 5000, 1000)


def _download_control(row):
    ctl = row.locator(ACTIVITY_DOWNLOAD).filter(
        has_text=re.compile(r"^\s*(download|file_download|get_app|cloud_download)\s*$", I))
    attr = row.locator("[title*='download' i], [alt*='download' i], [aria-label*='download' i], "
                       "[mattooltip*='download' i], [ng-reflect-message*='download' i]")
    for loc in (ctl, attr, row.get_by_role("button", name=re.compile(r"download", I))):
        for i in range(min(loc.count(), 5)):
            if _visible(loc.nth(i)):
                return loc.nth(i)
    return None


def _row_text(row):
    try:
        return re.sub(r"\s+", " ", row.inner_text(timeout=2000)).strip()
    except PWError:
        return ""


def find_activity_row(tab, ref=None, fy=None):
    """(row, download control or None, how it was found) for a queued AIS JSON.

    By Reference ID first. If that request is not ready yet (or has no id), the newest row for
    the same financial year that does offer a download: an earlier request for that year."""
    rows = tab.locator(ACTIVITY_ROWS)
    if ref:
        mine = rows.filter(has_text=re.compile(re.escape(ref)))
        if mine.count():
            row = mine.last                           # innermost when rows nest
            ctl = _download_control(row)
            if ctl is not None or not fy:
                return row, ctl, f"Reference ID {ref}"
    if fy:
        a, b = fy.split("-")
        year_re = re.compile(rf"{a}\s*-\s*(?:20)?{b[-2:]}(?!\d)")
        for i in range(min(rows.count(), 60)):        # the list is newest first
            row = rows.nth(i)
            text = _row_text(row)
            if not year_re.search(text) or (re.search(r"\bPDF\b", text, I) and not re.search(r"JSON|Utility", text, I)):
                continue
            ctl = _download_control(row)
            if ctl is not None:
                return row, ctl, f"an earlier request for FY {fy}"
    if ref:
        mine = rows.filter(has_text=re.compile(re.escape(ref)))
        if mine.count():
            return mine.last, None, f"Reference ID {ref}"
    return None, None, None


def download_from_activity_history(tab, log, ref=None, fy=None, ask_captcha=None, captcha_tries=3):
    """Download a queued AIS JSON from Activity History (already open). Returns the Download.
    PortalStop ais_queued when the request is not listed or not ready yet."""
    row, ctl, how = find_activity_row(tab, ref, fy)
    what = f"FY {fy}" + (f" (Reference ID {ref})" if ref else "")
    if row is None:
        raise PortalStop("ais_queued", f"The queued AIS for {what} is not in Activity History yet.")
    text = _row_text(row)
    log(f"  Activity History row ({how}): {text[:160]}")
    if ctl is None:
        raise PortalStop("ais_queued", f"The queued AIS for {what} is still being prepared "
                         f"(Activity History shows: {text[:120]}). The next fetch downloads it.")
    downloads, pages = [], []
    on_download = lambda d: downloads.append(d)
    on_page = lambda p: pages.append(p)
    tab.on("download", on_download)
    tab.context.on("page", on_page)
    try:
        log("  clicking Download in Activity History")
        _click(ctl)
        dl = await_download(tab, log, downloads, pages, ask_captcha=ask_captcha, captcha_tries=captcha_tries,
                            timeout_s=ACTIVITY_DOWNLOAD_TIMEOUT_S, reclick=lambda: _click(ctl), fmt="JSON")
    finally:
        tab.remove_listener("download", on_download)
        tab.context.remove_listener("page", on_page)
    if dl is None:
        raise PortalStop("download_missing", f"The Activity History download for {what} did not start "
                         f"within {ACTIVITY_DOWNLOAD_TIMEOUT_S} s.")
    return dl


CAPTCHA_INPUTS = ("#captchaInput", "input[id*='captcha' i]", "input[name*='captcha' i]",
                  "input[formcontrolname*='captcha' i]", "input[placeholder*='captcha' i]")
CAPTCHA_REJECTED_RE = re.compile(r"invalid captcha|incorrect captcha|captcha (is )?(invalid|incorrect|wrong)", I)

_TAG_CAPTCHA_JS = """(input) => {
    document.querySelectorAll('[data-captcha-shot]').forEach((e) => e.removeAttribute('data-captcha-shot'));
    // The CAPTCHA picture nearest the answer field (the app shows it at 220x70).
    let el = input.parentElement;
    for (let i = 0; i < 6 && el; i++, el = el.parentElement) {
        const pic = [...el.querySelectorAll('img, canvas, svg')].find((p) => {
            const r = p.getBoundingClientRect(); return r.width >= 60 && r.height >= 20; });
        if (pic) { pic.setAttribute('data-captcha-shot', '1'); return true; }
    }
    const dialog = input.closest('[role=dialog], .modal-content, .modal, mat-dialog-container');
    if (dialog) { dialog.setAttribute('data-captcha-shot', '1'); return true; }
    return false;
}"""


def captcha_image(tab, box):
    """PNG of the CAPTCHA picture (or, failing that, its popup or the screen)."""
    try:
        if box.evaluate(_TAG_CAPTCHA_JS):
            return tab.locator("[data-captcha-shot='1']").first.screenshot(timeout=5000)
    except PWError:
        pass
    return tab.screenshot()


def _captcha_src(tab, box):
    """Something that changes when the portal shows a new CAPTCHA picture."""
    try:
        return box.evaluate("""(input) => {
            let el = input.parentElement;
            for (let i = 0; i < 6 && el; i++, el = el.parentElement) {
                const pic = el.querySelector('img, canvas');
                if (pic) return pic.tagName === 'IMG' ? pic.src : pic.toDataURL();
            }
            return null;
        }""")
    except PWError:
        return None


def _captcha_submit_button(tab, box):
    """The Proceed / Submit button in the CAPTCHA's own popup."""
    name = re.compile(r"^\s*(proceed|submit|verify|continue|download)\s*$", I)
    try:
        dialog = box.locator("xpath=ancestor::*[contains(@class,'modal-content') or @role='dialog'][1]")
        if dialog.count():
            btn = dialog.first.get_by_role("button", name=name).first
            if _visible(btn):
                return btn
    except PWError:
        pass
    btn = tab.get_by_role("button", name=re.compile(r"^\s*proceed\s*$", I)).last
    return btn if _visible(btn) else None


def _wait_captcha_result(tab, box, old_src, downloads, seconds=10):
    """After Proceed: wait for a file, a rejection (with a new picture), or the popup to go."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        tab.wait_for_timeout(500)
        if downloads or not _visible(box):
            return
        if CAPTCHA_REJECTED_RE.search(_body_text(tab, 1000)) and _captcha_src(tab, box) != old_src:
            return


def _ais_dialog_open(tab):
    """Each dialog row has a button labelled just "Download"; the page's opener reads
    "Download AIS/TIS (F.Y. ...)", so it does not match."""
    return _visible(tab.get_by_role("button", name=DIALOG_DOWNLOAD_RE).first)


def _ais_dialog_rows(tab):
    try:
        return tab.evaluate("""() => [...document.querySelectorAll('button')]
            .filter((b) => /^\\s*download\\s*$/i.test(b.innerText || ''))
            .map((b) => {
                let el = b.parentElement;
                for (let i = 0; i < 4 && el && (el.innerText || '').trim().length <= 'Download'.length; i++) {
                    el = el.parentElement;
                }
                return ((el && el.innerText) || '').replace(/\\s+/g, ' ').replace(/download\\s*$/i, '').trim().slice(0, 90);
            })""")
    except PWError:
        return []


# --- Financial year --------------------------------------------------------
#
# The AIS page shows one financial year at a time; the opener button reads
# "Download AIS/TIS (F.Y. 2026-27)". The year selector is found by looking for a control
# whose text is a year like "2025-26": a native <select>, a custom dropdown, or one
# button/tab per year. (On the live portal it has not been seen yet: taxdocs found only
# the opener, so without a selector the agent fetches the year the page shows.)

FY_RE = re.compile(r"(20\d{2})\s*-\s*(?:20)?(\d{2})(?!\d)")

_TAG_FY_TRIGGERS_JS = """() => {
    const FY = /20\\d{2}\\s*-\\s*(?:20)?\\d{2}(?!\\d)/;
    // Visible to a person: also not inside a faded-out (opacity 0) or hidden ancestor, such as
    // the previous year's download dialog that the portal keeps in the page.
    const visible = (el) => {
        const r = el.getBoundingClientRect();
        if (r.width <= 1 || r.height <= 1) return false;
        for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
            const st = getComputedStyle(e);
            if (st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity) < 0.05) return false;
        }
        return true;
    };
    const interactive = (el) => {
        const tag = el.tagName.toLowerCase(), role = el.getAttribute('role') || '';
        return ['select', 'mat-select', 'ng-select', 'button', 'a', 'p-dropdown'].includes(tag)
            || ['combobox', 'button', 'listbox', 'tab', 'radio', 'menuitem'].includes(role)
            || el.hasAttribute('aria-haspopup') || /select|dropdown|picker/i.test(el.className || '')
            || getComputedStyle(el).cursor === 'pointer';
    };
    document.querySelectorAll('[data-fy-trigger]').forEach((e) => e.removeAttribute('data-fy-trigger'));
    const out = [], seen = new Set();
    for (const el of document.querySelectorAll('body *')) {
        const own = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ');
        if (!FY.test(own) || !visible(el)) continue;
        // A real year control reads like "2026-27" or "F.Y. 2026-27", not a sentence. The AIS
        // Instructions page runs a notice ticker ("New Tax Year ... 2026-27 has been enabled in
        // AIS.") whose year must not be mistaken for a year selector; skip long/notice-like text.
        const ownT = own.replace(/\\s+/g, ' ').trim();
        if (ownT.length > 28 || /enabled|has been|please|regret|w\\.e\\.f|with effect|notice|caused/i.test(ownT)) continue;
        let t = el;
        for (let i = 0; i < 5 && t && !interactive(t); i++) t = t.parentElement;
        if (!t || !interactive(t) || seen.has(t)) continue;
        const text = (t.innerText || t.value || '').replace(/\\s+/g, ' ').trim();
        if (/download ais|download tis/i.test(text) || text.length > 80) continue;
        seen.add(t);
        t.setAttribute('data-fy-trigger', String(out.length));
        const dd = t.hasAttribute('aria-haspopup') || /dropdown|select|picker|combobox/i.test(t.className || '')
            || ['select', 'mat-select', 'ng-select', 'p-dropdown'].includes(t.tagName.toLowerCase())
            || ['combobox', 'listbox'].includes(t.getAttribute('role') || '');
        out.push({ i: out.length, text, tag: t.tagName.toLowerCase(), role: t.getAttribute('role') || '', dd });
    }
    return out;
}"""

_TAG_FY_OPTIONS_JS = """() => {
    const FY = /20\\d{2}\\s*-\\s*(?:20)?\\d{2}(?!\\d)/;
    document.querySelectorAll('[data-fy-opt]').forEach((e) => e.removeAttribute('data-fy-opt'));
    const sel = '[role="option"], mat-option, .mat-option, .mat-mdc-option, .ng-option, '
              + '.dropdown-item, .p-dropdown-item, li, [role="menuitem"], [role="radio"]';
    const out = [];
    for (const el of document.querySelectorAll(sel)) {
        if (el.closest('[data-fy-trigger]')) continue;
        const r = el.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) continue;
        const text = (el.innerText || '').replace(/\\s+/g, ' ').trim();
        if (!FY.test(text) || text.length > 60) continue;
        el.setAttribute('data-fy-opt', String(out.length));
        out.push({ i: out.length, text });
    }
    return out;
}"""


def fy_key(text):
    """'F.Y. 2026-27', '2026-2027' -> '2026-27'; None if no year."""
    m = FY_RE.search(text or "")
    return f"{m[1]}-{m[2]}" if m else None


def current_fy(tab):
    """The year the AIS page is showing, read from the opener button."""
    opener = tab.locator("button", has_text=AIS_TIS_BUTTON_RE).first
    try:
        if _visible(opener):
            return fy_key(opener.inner_text(timeout=2000))
    except PWError:
        pass
    # A year dropdown: the year it has selected.
    for sel in tab.locator("select").all():
        try:
            if _visible(sel):
                chosen = fy_key(sel.evaluate("(s) => s.options[s.selectedIndex]?.text || ''"))
                if chosen:
                    return chosen
        except PWError:
            continue
    # The opener was renamed or is missing: fall back to a "F.Y. 2026-27" anywhere on the page.
    m = re.search(r"F\.?\s?Y\.?\s*:?\s*(20\d{2}\s*-\s*(?:20)?\d{2})(?!\d)", _body_text(tab, 2000), I)
    return fy_key(m[1]) if m else None


def find_fy_picker(tab):
    """{'kind': 'select'|'dropdown'|'buttons', 'years': [...newest first]} or None."""
    for sel in tab.locator("select").all():
        if not _visible(sel):
            continue
        labels = [t.strip() for t in sel.locator("option").all_inner_texts()]
        years = {fy_key(t): t for t in labels if fy_key(t)}
        if years:
            return {"kind": "select", "locator": sel, "labels": years, "years": _newest_first(years)}

    try:
        triggers = tab.evaluate(_TAG_FY_TRIGGERS_JS)
    except PWError:
        triggers = []

    keys = {fy_key(t["text"]) for t in triggers}
    if len(keys) >= 2:
        return {"kind": "buttons", "years": _newest_first({k: 1 for k in keys if k})}

    for t in triggers:
        options = _open_fy_dropdown(tab, t["i"])
        _close_fy_dropdown(tab)
        years = {fy_key(o["text"]): o["text"] for o in options if fy_key(o["text"])}
        if years:
            return {"kind": "dropdown", "years": _newest_first(years)}
    return None


_TAG_AIS_TAB_JS = """() => {
    // The 'AIS' tab sits next to 'Instructions' (its label may carry an icon: "AIS 💡").
    // The top menu also has an 'AIS' item, next to 'Home', which only reloads Instructions.
    const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 1 && r.height > 1; };
    const label = (el) => (el.innerText || '').replace(/\\s+/g, ' ').trim();
    const clickable = 'a, button, [role="tab"], li';
    document.querySelectorAll('[data-ais-tab]').forEach((e) => e.removeAttribute('data-ais-tab'));
    const instructions = [...document.querySelectorAll(clickable)]
        .filter((el) => vis(el) && /^instructions$/i.test(label(el)));
    for (const ins of instructions) {
        let box = ins.parentElement;
        for (let i = 0; i < 4 && box; i++, box = box.parentElement) {
            const ais = [...box.querySelectorAll(clickable)]
                .find((el) => vis(el) && el !== ins && !el.contains(ins) && /^AIS\\b/i.test(label(el))
                              && label(el).length <= 12);
            if (ais) {
                const target = ais.querySelector('a, button, [role="tab"]') || ais;
                target.setAttribute('data-ais-tab', '1');
                return label(target);
            }
        }
    }
    return null;
}"""


def show_ais_tab(tab, log):
    """Open the 'AIS' tab next to 'Instructions': the year selector and the download are
    there (some accounts' Instructions page has no download button at all). True if a click
    was made."""
    try:
        found = tab.evaluate(_TAG_AIS_TAB_JS)
    except PWError:
        found = None
    if not found:
        log("  no 'AIS' tab next to 'Instructions' found")
        return False
    log(f"  opening the '{found}' tab next to Instructions")
    try:
        tab.locator("[data-ais-tab='1']").first.click(timeout=10000)
    except PWError as e:
        log("  could not open it: " + _short(e))
        return False
    # Its data loads a moment after the tab switch; poll for a year or a download button to show,
    # rather than waiting for network idle (the AIS SPA long-polls and never goes idle).
    _wait_until(tab, lambda: bool(
        re.search(r"20\d{2}\s*-\s*(?:20)?\d{2}", _body_text(tab, 800))
        or _visible(tab.get_by_role("button", name=re.compile(r"download", I)).first)), 8, step_ms=250)
    log("  AIS tab: " + tab.url.split("?")[0])
    return True


def fy_diagnostics(tab):
    """Visible text that looks like a financial year, and the dropdown-like controls, so the
    year selector can be fixed from one failed run."""
    try:
        info = tab.evaluate("""() => {
            const FY = /20\\d{2}\\s*-\\s*(?:20)?\\d{2}(?!\\d)/;
            const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 1 && r.height > 1; };
            const desc = (el) => [el.tagName.toLowerCase(), el.getAttribute('role') || '', el.id || '',
                String(el.className || '').slice(0, 60)].filter(Boolean).join(' ');
            const years = [], drops = [];
            for (const el of document.querySelectorAll('body *')) {
                const own = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ').trim();
                if (FY.test(own) && vis(el)) years.push(desc(el) + ' :: ' + own.slice(0, 80));
            }
            for (const el of document.querySelectorAll('select, mat-select, ng-select, p-dropdown, [role="combobox"], [role="listbox"], [aria-haspopup], [class*="dropdown" i], [class*="select" i]')) {
                if (vis(el)) drops.push(desc(el) + ' :: ' + (el.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 60));
            }
            return { url: location.href.split('?')[0], years: years.slice(0, 25), drops: drops.slice(0, 25) };
        }""")
    except PWError as e:
        return "(could not read the page: " + _short(e) + ")"
    return ("at " + info["url"] + "\ntext that looks like a year:\n  " + "\n  ".join(info["years"])
            + "\ndropdown-like controls:\n  " + "\n  ".join(info["drops"]))


def nav_diagnostics(tab):
    """Every visible tab / menu item / link on the AIS page (short label + where it points),
    so the route to other financial years can be found from one failed run. The year selector
    on the live portal is not on the Instructions landing page; this shows what else is there
    to click (e.g. an 'AIS' or 'Activity History' tab) to reach it."""
    try:
        items = tab.evaluate("""() => {
            const vis = (el) => { const r = el.getBoundingClientRect();
                return r.width > 1 && r.height > 1 && getComputedStyle(el).visibility !== 'hidden'; };
            const sel = 'a, button, [role="tab"], [role="menuitem"], [role="button"], li, .nav-link, .tab';
            const out = [], seen = new Set();
            for (const el of document.querySelectorAll(sel)) {
                if (!vis(el)) continue;
                const text = (el.innerText || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
                if (!text || text.length > 40) continue;
                const href = el.getAttribute('href') || (el.getAttribute('routerlink') || '');
                const key = text + '|' + href;
                if (seen.has(key)) continue;
                seen.add(key);
                out.push({ text, tag: el.tagName.toLowerCase(),
                           role: el.getAttribute('role') || '', href });
            }
            return out.slice(0, 60);
        }""")
    except PWError as e:
        return "(could not read the page: " + _short(e) + ")"
    lines = [f"  {i['text']!r}  <{i['tag']}{(' role=' + i['role']) if i['role'] else ''}>"
             + (f"  -> {i['href']}" if i['href'] else "") for i in items]
    return "visible tabs / menu items / links:\n" + "\n".join(lines)


def fy_controls_present(tab):
    """A year selector seems to be on screen: a dropdown with year options, or controls whose
    text is a year. Only looks (no clicks), so it is safe to call between LLM moves."""
    for sel in tab.locator("select").all():
        try:
            if _visible(sel) and any(fy_key(t) for t in sel.locator("option").all_inner_texts()):
                return True
        except PWError:
            continue
    try:
        return bool(tab.evaluate(_TAG_FY_TRIGGERS_JS))
    except PWError:
        return False


def _newest_first(years):
    return sorted(years, key=lambda k: int(k[:4]), reverse=True)


def _open_fy_dropdown(tab, trigger_index):
    trig = tab.locator(f"[data-fy-trigger='{trigger_index}']").first
    try:
        trig.click(timeout=5000)
    except PWError:
        return []
    tab.wait_for_timeout(900)
    try:
        return tab.evaluate(_TAG_FY_OPTIONS_JS)
    except PWError:
        return []


def _close_fy_dropdown(tab):
    try:
        tab.keyboard.press("Escape")
        tab.wait_for_timeout(400)
    except PWError:
        pass


def select_fy(tab, picker, key, log):
    """Switch the page to financial year `key`. True when the page confirms it (or cannot
    say), False when it clearly shows another year."""
    if picker["kind"] == "select":
        try:
            picker["locator"].select_option(label=picker["labels"][key])
        except PWError as e:
            log("  could not pick the year: " + _short(e))
            return False
    else:
        try:
            triggers = tab.evaluate(_TAG_FY_TRIGGERS_JS)
        except PWError:
            triggers = []
        if picker["kind"] == "buttons":
            target = next((t for t in triggers if fy_key(t["text"]) == key), None)
            if not target:
                log(f"  no button for F.Y. {key} on the page (year controls: "
                    + (", ".join(t["text"] for t in triggers) or "none") + ")")
                return False
            _click(tab.locator(f"[data-fy-trigger='{target['i']}']").first)
        else:
            if not triggers:
                log("  the year dropdown is not on the page (or something is covering it)")
                return False
            # The real dropdown (e.g. the "F.Y. 2026-27" toggle), not some other control that
            # happens to show a year.
            trig = next((t for t in triggers if t.get("dd")), triggers[0])
            if fy_key(trig["text"]) != key:
                cover = _covering(tab, trig["i"])
                if cover:
                    log(f"  the year dropdown is covered by {cover}")
                    dismiss_popups(tab, log)
                    try:
                        triggers = tab.evaluate(_TAG_FY_TRIGGERS_JS)
                    except PWError:
                        triggers = []
                    if not triggers:
                        log("  the year dropdown is gone after closing the popup")
                        return False
                    trig = next((t for t in triggers if t.get("dd")), triggers[0])
                    cover = _covering(tab, trig["i"])
                    if cover:
                        log(f"  the year dropdown is still covered by {cover}")
                        return False
                options = _open_fy_dropdown(tab, trig["i"])
                option = next((o for o in options if fy_key(o["text"]) == key), None)
                if not option:
                    _close_fy_dropdown(tab)
                    log(f"  the year dropdown '{trig['text']}' "
                        + (f"lists {', '.join(o['text'] for o in options)}, not F.Y. {key}" if options
                           else "did not open (a popup may be covering it)"))
                    return False
                try:
                    _click(tab.locator(f"[data-fy-opt='{option['i']}']").first)
                except PWError as e:
                    _close_fy_dropdown(tab)
                    log(f"  could not choose F.Y. {key} in the dropdown: " + _short(e))
                    return False
    _settle(tab, 20000, 1500)
    shown = current_fy(tab)
    for _ in range(20):
        if shown in (None, key):
            break
        tab.wait_for_timeout(500)
        shown = current_fy(tab)
    if shown not in (None, key):
        log(f"  the page still shows F.Y. {shown}, not {key}")
        return False
    return True


def _confirm_ok(tab, log):
    ok = tab.get_by_role("button", name=re.compile(r"^\s*(ok|okay)\s*$", I)).first
    if _visible(ok):
        log("  confirming")
        _click(ok)


def close_dialog(tab):
    close = (tab.locator("button, [role='button']", has_text=re.compile(r"^\s*[×x]\s*$", I))
             .or_(tab.locator("[aria-label*='close' i], .close, .btn-close, "
                              "[data-dismiss='modal'], [data-bs-dismiss='modal']")).first)
    if _visible(close):
        try:
            _click(close, timeout=5000)
        except PWError:
            pass
        tab.wait_for_timeout(500)
    if _ais_dialog_open(tab):
        try:
            tab.keyboard.press("Escape")
            tab.wait_for_timeout(500)
        except PWError:
            pass


# ---------------------------------------------------------------------------
# Filed returns (e-File > Income Tax Returns > View Filed Returns)
# ---------------------------------------------------------------------------
#
# The page lists one card per filing: "A.Y. 2026-27", "ITR : ITR-2", "Acknowledgement No :
# 4148...", "Filing Date : Jul 12, 2026", and the buttons Download Form / Download Receipt /
# Download JSON. Older filings appear after the "View More" button at the bottom (and there
# may be page arrows).

RETURN_DOCS = (("form", "Download Form"), ("receipt", "Download Receipt"), ("json", "Download JSON"))
RETURN_DOWNLOAD_TIMEOUT_S = 120


def on_filed_returns(page):
    text = _body_text(page, 2000)
    return bool(re.search(r"View Filed Returns", text, I)
                and re.search(r"Filings? till date|Acknowledgement No|no (records|returns) found", text, I))


EFILE_RE = re.compile(r"^\s*(expand_more\s*)?e-File(\s*expand_more)?\s*$", I)
ITR_MENU_RE = re.compile(r"^\s*Income Tax Returns?\s*(expand_more|chevron_right)?\s*$", I)
VIEW_FILED_RE = re.compile(r"^\s*View Filed Returns\s*$", I)


def _hover_nav(page, name_re, log, label):
    """Hover a top-menu / submenu item so its dropdown cascades open. Parent items are
    anchors that NAVIGATE when clicked (e.g. e-File -> the e-File landing page), so they must
    only be hovered, never clicked."""
    items = page.locator("a, button, [role='menuitem'], span").filter(has_text=name_re)
    for i in range(min(items.count(), 10)):
        loc = items.nth(i)
        if not _visible(loc):
            continue
        try:
            loc.hover(timeout=4000)
            page.wait_for_timeout(650)
            log(f"  hover {label}")
            return True
        except PWError:
            continue
    return False


def _click_nav(page, name_re, log, label):
    items = page.locator("a, button, [role='menuitem']").filter(has_text=name_re)
    for i in range(min(items.count(), 10)):
        loc = items.nth(i)
        if not _visible(loc):
            continue
        try:
            loc.click(timeout=5000)
            log(f"  click {label}")
            return True
        except PWError:
            continue
    return False


def open_filed_returns(page, log, assist=None):
    """From any signed-in e-Filing page to View Filed Returns.

    e-File and Income Tax Returns are HOVERED (clicking them opens 'File Income Tax Return'
    instead); only 'View Filed Returns' is clicked."""
    if on_filed_returns(page):
        return
    log("Opening e-File > Income Tax Returns > View Filed Returns")
    dismiss_logout_prompt(page, log)
    for _ in range(2):
        try:
            if not _visible(page.locator("a#e-File").first) and not _hover_nav(page, EFILE_RE, log, "e-File"):
                try:
                    open_hamburger(page, log)
                except PortalStop:
                    pass
            _hover_nav(page, EFILE_RE, log, "e-File")
            _hover_nav(page, ITR_MENU_RE, log, "Income Tax Returns")
            if _click_nav(page, VIEW_FILED_RE, log, "View Filed Returns"):
                for _ in range(24):
                    if on_filed_returns(page):
                        return
                    page.wait_for_timeout(500)
        except PWError as e:
            log("  menu attempt failed: " + _short(e))
        if on_filed_returns(page):
            return
        try:
            page.mouse.move(0, 0)      # close any open dropdown before the next attempt
        except PWError:
            pass
        page.wait_for_timeout(700)
    _settle(page, 20000, 1500)
    if on_filed_returns(page):
        return
    if assist and assist(page, "Reach the 'View Filed Returns' page (the e-File menu > Income Tax Returns > "
                               "View Filed Returns), which lists already-filed income-tax returns. Open the "
                               "menus by hovering; do NOT open 'File Income Tax Return'.",
                         lambda: on_filed_returns(page)):
        return
    log(dump_controls(page))
    raise PortalStop("element_missing", "Could not reach View Filed Returns.")


_TAG_CARDS_JS = """() => {
    const AY = /A\\.?\\s*Y\\.?\\s*:?\\s*(20\\d{2}\\s*-\\s*\\d{2})/i;
    document.querySelectorAll('[data-fr-card]').forEach((e) => e.removeAttribute('data-fr-card'));
    document.querySelectorAll('[data-fr-doc]').forEach((e) => e.removeAttribute('data-fr-doc'));
    const out = [];
    for (const el of document.querySelectorAll('body *')) {
        const own = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ').trim();
        if (!/^A\\.?\\s*Y\\.?\\s*:?\\s*20\\d{2}\\s*-\\s*\\d{2}$/i.test(own)) continue;
        let card = el.parentElement;
        while (card && !/Acknowledgement/i.test(card.innerText || '')) card = card.parentElement;
        if (!card || card.hasAttribute('data-fr-card')) continue;
        if (((card.innerText || '').match(/A\\.?\\s*Y\\.?\\s*:?\\s*20\\d{2}/gi) || []).length > 1) continue;
        const i = out.length;
        card.setAttribute('data-fr-card', String(i));
        const text = card.innerText || '';
        const docs = [];
        for (const b of card.querySelectorAll('button, a')) {
            const t = (b.innerText || '').replace(/\\s+/g, ' ').trim();
            const m = /^(?:file_download\\s*)?Download (Form|Receipt|JSON)$/i.exec(t);
            if (m) { const d = m[1].toLowerCase(); b.setAttribute('data-fr-doc', i + '-' + d); docs.push(d); }
        }
        const pick = (re) => { const m = re.exec(text); return m ? m[1].trim() : ''; };
        out.push({
            i, docs,
            assessment_year: (AY.exec(text) || [, ''])[1].replace(/\\s/g, ''),
            itr_form: pick(/ITR\\s*:\\s*(ITR\\s*-?\\s*[0-9A-Z]+)/i).replace(/\\s/g, ''),
            ack_no: pick(/Acknowledgement\\s*No\\.?\\s*:?\\s*(\\d{6,})/i),
            filing_type: pick(/Filing Type\\s*:?\\s*\\n?\\s*([A-Za-z ()]+?)\\s*\\n/i),
            filing_date: pick(/Filing Date\\s*:?\\s*([A-Za-z]{3,9}\\s+\\d{1,2},\\s*\\d{4})/i),
            status: pick(/Filing Type[^\\n]*\\n[^\\n]*\\n\\s*([^\\n]+(?:\\n(?![A-Z][a-z]{2} \\d)[^\\n]+)?)/i)
                    .replace(/\\s+/g, ' ').slice(0, 100),
        });
    }
    return out;
}"""


def read_return_cards(page):
    """The filing cards on screen (tagged for clicking), each a dict with assessment_year,
    itr_form, ack_no, filing_type, filing_date (ISO), status and the documents offered."""
    try:
        cards = page.evaluate(_TAG_CARDS_JS)
    except PWError:
        return []
    for c in cards:
        c["filing_date"] = _iso_date(c.get("filing_date"))
    return [c for c in cards if c["assessment_year"] and c["ack_no"]]


def _iso_date(text):
    from datetime import datetime
    for fmt in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime((text or "").strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return ""


NO_RETURNS_RE = re.compile(r"no (records|returns|filings?) (found|available)", I)


def wait_for_return_cards(page, timeout_s=15):
    """View Filed Returns shows its heading ('Filings till date') before the filing cards load;
    reading the list in that gap finds nothing. Wait until cards are on screen or the portal
    says there are none. Returns the cards ([] when there are none or they never came)."""
    deadline = time.time() + timeout_s
    while True:
        cards = read_return_cards(page)
        if cards or NO_RETURNS_RE.search(_body_text(page, 1000)) or time.time() > deadline:
            return cards
        page.wait_for_timeout(400)


def portal_says_no_returns(page):
    return bool(NO_RETURNS_RE.search(_body_text(page, 2000)))


def show_all_filings(page, log, max_clicks=30):
    """Press the bottom 'View More' button until no more filings appear. Returns the count."""
    count = len(read_return_cards(page))   # also tags the cards ([data-fr-card])
    for _ in range(max_clicks):
        # Only a list-level View More. The live portal also puts a View More inside each card,
        # which expands that filing's status timeline and never adds filings.
        more = page.locator("button:not([data-fr-card] *), a:not([data-fr-card] *)").filter(
            has_text=re.compile(r"^\s*View More\s*$", I)).last
        if not _visible(more):
            break
        log(f"  {count} filings listed; pressing View More")
        _click(more)
        grown = False
        for _ in range(16):
            page.wait_for_timeout(500)
            n = len(read_return_cards(page))
            if n > count:
                count, grown = n, True
                break
        if not grown:
            break
    return count


_PAGER_RE = re.compile(r"(\d+)\s*of\s*(\d+)\s*pages?", I)

# The live portal's pager is a row "|<  <  1 of 3 pages  >  >|" of unlabelled icons, so no
# role/label selector finds the arrow. Find the "N of M pages" text, then the nearest small
# element just to its right on the same row (the ">"; ">|" is further right), climb to its
# clickable ancestor and tag it [data-itr-pager=next]. Returns {found, disabled}.
_TAG_NEXT_PAGE_JS = r"""() => {
    document.querySelectorAll('[data-itr-pager]').forEach((e) => e.removeAttribute('data-itr-pager'));
    const PAGER = /^\s*\d+\s*of\s*\d+\s*pages?\s*$/i;
    let label = null;
    for (const el of document.querySelectorAll('body *')) {
        if (PAGER.test(el.innerText || '') && el.getBoundingClientRect().width > 0) label = el;  // innermost wins
    }
    if (!label) return {found: false};
    const r = label.getBoundingClientRect(), mid = (r.top + r.bottom) / 2;
    const cands = [];
    for (const el of document.querySelectorAll('button, a, [role=button], [tabindex], li, span, i, svg, mat-icon')) {
        if (el === label || el.contains(label) || label.contains(el)) continue;
        const b = el.getBoundingClientRect();
        if (!b.width || !b.height || b.width > 80 || b.height > 80) continue;
        if (b.left < r.right - 2 || b.left > r.right + 120) continue;
        if (Math.abs((b.top + b.bottom) / 2 - mid) > 20) continue;
        cands.push({el, left: b.left, area: b.width * b.height});
    }
    if (!cands.length) return {found: false};
    const minLeft = Math.min(...cands.map((c) => c.left));
    const near = cands.filter((c) => c.left - minLeft < 4).sort((a, b) => b.area - a.area);
    let el = near[0].el;                                   // the arrow's outermost small box
    const click = el.closest('button, a, [role=button], li');
    if (click && click.getBoundingClientRect().width <= 80) el = click;
    const off = (e) => e && (e.disabled || e.getAttribute('aria-disabled') === 'true'
                             || /disabled/i.test(e.className && e.className.baseVal !== undefined
                                                 ? e.className.baseVal : e.className || ''));
    const disabled = [el, el.parentElement, el.closest('li')].some(off);
    el.setAttribute('data-itr-pager', 'next');
    return {found: true, disabled};
}"""


def next_returns_page(page, log, assist=None):
    """Go to the next page of filings if the list has several pages. True if it moved."""
    m = _PAGER_RE.search(_body_text(page, 2000))
    if not m or int(m[1]) >= int(m[2]):
        return False
    current = int(m[1])
    moved = lambda: (lambda k: bool(k) and int(k[1]) > current)(_PAGER_RE.search(_body_text(page, 2000)))

    def click_and_wait(locator):
        _click(locator)
        for _ in range(16):
            page.wait_for_timeout(500)
            if moved():
                return True
        return False

    # 1. The arrow right of "N of M pages" (the live portal's unlabelled icons).
    try:
        tag = page.evaluate(_TAG_NEXT_PAGE_JS)
    except PWError:
        tag = {"found": False}
    if tag.get("found") and not tag.get("disabled"):
        log(f"  page {current} of {m[2]} done; next page")
        if click_and_wait(page.locator("[data-itr-pager=next]").first):
            return True
    # 2. A labelled next-page control (other pagers).
    nxt = page.locator("button[aria-label*='next' i], [aria-label*='next page' i], [title*='next page' i], "
                       "li.next a, .pagination-next")
    if _visible(nxt.first):
        log(f"  page {current} of {m[2]} done; next page")
        if click_and_wait(nxt.first):
            return True
    if assist and assist(page, f"Go to the next page of the filed-returns list (page {current} of {m[2]} is "
                               "shown). Do not download anything.", moved):
        return True
    return False


def download_return_doc(page, card, doc, log, *, ask_captcha=None, captcha_tries=3, assist=None):
    """Press card's 'Download <doc>' and return the Download (CAPTCHA via ask_captcha)."""
    label = dict(RETURN_DOCS)[doc]
    downloads, pages = [], []
    on_download = lambda d: downloads.append(d)
    on_page = lambda p: pages.append(p)
    page.on("download", on_download)
    page.context.on("page", on_page)
    try:
        btn = page.locator(f"[data-fr-doc='{card['i']}-{doc}']").first
        if _visible(btn):
            try:
                btn.scroll_into_view_if_needed(timeout=3000)
            except PWError:
                pass
            log(f"  A.Y. {card['assessment_year']}: {label}")
            _click(btn)

            def reclick():
                # The first click usually did start the download (a large Form PDF can take a
                # minute or more), so a second click that fails must not end the run: scroll the
                # button back into view, and if it still cannot be clicked keep waiting for the file.
                if not _visible(btn):
                    return
                try:
                    btn.scroll_into_view_if_needed(timeout=3000)
                    _click(btn)
                except PWError as e:
                    log(f"  could not press {label} again ({str(e).splitlines()[0][:80]}); still waiting for the file")
        else:
            goal = (f"On View Filed Returns, press '{label}' for the return of A.Y. {card['assessment_year']} "
                    f"({card.get('itr_form') or 'ITR'}). Only that one button.")
            started = lambda: bool(downloads) or first_visible(page, CAPTCHA_INPUTS) is not None
            if not (assist and assist(page, goal, started)):
                raise PortalStop("element_missing", f"No '{label}' button for A.Y. {card['assessment_year']}.")
            reclick = None
        dl = await_download(page, log, downloads, pages, ask_captcha=ask_captcha, captcha_tries=captcha_tries,
                            timeout_s=RETURN_DOWNLOAD_TIMEOUT_S, reclick=reclick)
        if dl is None:
            raise PortalStop("download_missing",
                             f"A.Y. {card['assessment_year']}: {label} did not download within 2 minutes.")
        return dl
    finally:
        page.remove_listener("download", on_download)
        page.context.remove_listener("page", on_page)


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------

def find_first_visible(page, selectors, timeout=30000):
    joined = ", ".join(selectors)
    try:
        page.wait_for_selector(joined, state="visible", timeout=timeout)
    except PWTimeout:
        return None
    return first_visible(page, selectors) or page.locator(joined).first


def first_visible(page, selectors):
    for sel in selectors:
        loc = page.locator(sel).first
        if _visible(loc):
            return loc
    return None


def click_exact_button(page, name, log, timeout=5000):
    btn = page.get_by_role("button", name=name, exact=True).first
    try:
        btn.wait_for(state="visible", timeout=timeout)
        log(f"  clicking {name}")
        btn.click(timeout=timeout)
        return True
    except PWError:
        return False


# Labels that mean "advance the form" on the login steps. Hardening (phase 2): the portal may
# rename "Continue" to any of these, so the advance click does not depend on one exact word.
ADVANCE_RE = re.compile(r"^\s*(continue|proceed|next|submit|login|log ?in|sign ?in|verify|confirm)\s*$", I)


def click_advance(page, log, label="Continue", fallback_field=None, timeout=8000):
    """Click the control that advances the form, resilient to its exact wording: the exact label
    first, then the synonym set (Continue/Proceed/Next/Submit/Login/…) across buttons, links and
    submit inputs. If none is clickable and `fallback_field` is given, press Enter in it (many
    Angular forms submit that way). Returns True when the form was advanced."""
    if click_exact_button(page, label, log, timeout=min(timeout, 4000)):
        return True
    candidates = (
        page.get_by_role("button", name=ADVANCE_RE).first,
        page.get_by_role("link", name=ADVANCE_RE).first,
        page.locator("button[type='submit'], input[type='submit']").first,
        page.locator("button, a, [role='button']").filter(has_text=ADVANCE_RE).first,
    )
    for loc in candidates:
        if not _visible(loc):
            continue
        try:
            word = (loc.inner_text(timeout=1000) or label).strip()[:24]
            loc.click(timeout=timeout)
            log(f"  clicking {label}" + (f" (matched '{word}')" if word.lower() != label.lower() else ""))
            return True
        except PWError:
            continue
    if fallback_field is not None:
        try:
            log(f"  no {label} button found; pressing Enter to advance the form")
            fallback_field.press("Enter", timeout=timeout)
            return True
        except PWError:
            pass
    return False


def click_button_by_name(page, name_re, log):
    for c in (page.get_by_role("button", name=name_re).first,
              page.locator("button", has_text=name_re).first,
              page.locator("input[type='submit']").first):
        if _visible(c):
            label = ((c.text_content() or "").strip() or "(submit)")[:40]
            log(f"  clicking {label}")
            try:
                c.click()
            except PWError:
                pass
            return True
    return False


def dump_controls(page, limit=80):
    """The visible controls on the page as one text block, to help fix a broken selector.
    Never includes values typed into input boxes (that would leak the password)."""
    try:
        if page.is_closed():
            return "(page closed)"
        info = page.evaluate("""(limit) => {
            const out = [];
            const sel = 'input, button, a, [role="button"], [role="menuitem"], select';
            for (const el of document.querySelectorAll(sel)) {
                const r = el.getBoundingClientRect();
                if (r.width === 0 && r.height === 0) continue;
                const type = (el.getAttribute('type') || '').toLowerCase();
                const isButtonInput = el.tagName === 'INPUT' && ['button', 'submit', 'reset'].includes(type);
                const text = el.tagName === 'INPUT' ? (isButtonInput ? el.value : '') : (el.innerText || '');
                out.push([el.tagName.toLowerCase(), type, el.id || '', el.getAttribute('placeholder') || '',
                          el.getAttribute('aria-label') || '', text.trim().replace(/\\s+/g, ' ').slice(0, 60)]
                         .filter(Boolean).join(' | '));
                if (out.length >= limit) break;
            }
            return { url: location.href, controls: out };
        }""", limit)
    except PWError as e:
        return "(could not list page controls: " + _short(e) + ")"
    return "Page controls at " + info["url"].split("?")[0] + ":\n" + "\n".join(info["controls"])


def _shown(locator):
    """Visible to a person: Playwright's is_visible() plus not faded out (opacity) by the
    element or any parent. The AIS dialog sits in the page at opacity 0 until opened."""
    if not _visible(locator):
        return False
    try:
        return locator.evaluate("""(el) => {
            for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
                const st = getComputedStyle(e);
                if (parseFloat(st.opacity) < 0.05 || st.visibility === 'hidden') return false;
            }
            return true;
        }""")
    except PWError:
        return False


def _visible(locator):
    try:
        return locator.is_visible()
    except PWError:
        return False


def _click(locator, timeout=10000):
    try:
        locator.click(timeout=timeout)
    except PWError:
        locator.click(force=True, timeout=timeout)


def _settle(page, network_timeout, extra_ms):
    try:
        page.wait_for_load_state("networkidle", timeout=network_timeout)
    except PWTimeout:
        pass
    page.wait_for_timeout(extra_ms)


def _body_text(page, timeout=2000):
    try:
        return page.locator("body").inner_text(timeout=timeout)
    except PWError:
        return ""


def _short(e):
    return str(e).split("\n")[0][:300]
