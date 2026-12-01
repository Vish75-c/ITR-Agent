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
    click_exact_button(page, "Continue", log, timeout=10000)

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
            click_exact_button(page, "Continue", log)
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


def handle_dual_login(page, log):
    if not DUAL_LOGIN_RE.search(_body_text(page, 2000)):
        return False
    log("Dual login prompt detected; clicking Login Here")
    return click_exact_button(page, "Login Here", log, timeout=10000)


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


def open_ais_portal(context, page, log, assist=None):
    """e-Filing menu -> AIS. Returns the AIS tab (a new page on ais.insight.gov.in).

    If the menu or its AIS link is not where it used to be, `assist` (Claude) finds the way
    and code checks that an AIS tab opened."""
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


def _past_ais_intro(tab, log):
    _settle(tab, 20000, 2000)
    log("AIS tab: " + tab.url.split("?")[0])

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
        _settle(tab, 15000, 1500)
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
            _settle(tab, 30000, 2500)
        try:
            tab.evaluate(_MARK_AIS_TRIED_JS)        # don't click the same control twice
        except PWError:
            pass
        if fy_controls_present(tab):
            log("  AIS statement view open; financial-year selector present")
            return True
    return False


# The AIS statement view (where the year dropdown is, reached for non-current years) has no
# single "Download AIS/TIS" button. Instead it shows two cards -- "Annual Information Statement
# (AIS - Form 168)" and "Taxpayer Information Summary (TIS)" -- each with its own download
# control. This tags the AIS card's control (not the TIS one) so the download is deterministic.
_TAG_AIS_DOWNLOAD_JS = """() => {
    const vis = (el) => { const r = el.getBoundingClientRect();
        return r.width > 1 && r.height > 1 && getComputedStyle(el).visibility !== 'hidden'; };
    const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
    document.querySelectorAll('[data-ais-dl]').forEach((e) => e.removeAttribute('data-ais-dl'));
    // The statement-view AIS card title is "Annual Information Statement (AIS - Form 168)" (the
    // card's own download control, often an icon button, sits right after it). The download
    // DIALOG, opened later, also lists "... - Form 168 - PDF/JSON" rows: exclude those by their
    // format suffix. Match on innerText (the title may be nested), kept short so a whole-page
    // container that happens to contain the phrase is not matched.
    const labels = [...document.querySelectorAll('div, span, h1, h2, h3, h4, p, a')].filter((el) => {
        const t = norm(el.innerText || el.textContent);
        return vis(el) && t.length <= 55 && /annual information statement/i.test(t)
            && /form\\s*168/i.test(t) && !/\\b(pdf|json|csv)\\b|utility/i.test(t);
    });
    // Signature of a control: its own text/aria/title/class plus any icon class or <use href>
    // inside it, lower-cased -- so a download icon button with no visible text is recognised.
    const sig = (b) => {
        const parts = [b.getAttribute('aria-label'), b.getAttribute('title'), b.getAttribute('class'), norm(b.innerText)];
        b.querySelectorAll('[class], use, [href]').forEach((e) => {
            parts.push(e.getAttribute('class'), e.getAttribute('href'), e.getAttribute('xlink:href'));
        });
        return parts.filter(Boolean).join(' ').toLowerCase();
    };
    for (const lab of labels) {
        let box = lab;
        for (let i = 0; i < 3 && box; i++, box = box.parentElement) {
            // Controls of THIS card: at/after the AIS title in document order (so the TIS card's
            // control, which precedes the title, is excluded), scoped to the card by `box`.
            let btns = [...box.querySelectorAll('button, a[role="button"], a[href]')].filter(vis)
                .filter((b) => !(lab.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_PRECEDING));
            if (!btns.length) continue;
            // The AIS card has a share/upload icon AND a download icon. Choose download: prefer
            // one that signals it; else drop share/upload/print/view; else take the last
            // (download sits to the right of share).
            const dl = btns.find((b) => /download|save/.test(sig(b)));
            const notShare = btns.filter((b) => !/upload|share|feedback|print|view|email/.test(sig(b)));
            const pick = dl || (notShare.length ? notShare[notShare.length - 1] : btns[btns.length - 1]);
            pick.setAttribute('data-ais-dl', '1');
            return norm(lab.innerText || lab.textContent).slice(0, 50);
        }
    }
    return null;
}"""


def find_ais_download_opener(tab):
    """A locator for the AIS card's download control on the statement view, or None.

    The Instructions landing page has a single "Download AIS/TIS (F.Y. ...)" button; the
    statement view (used for other years) has per-card controls instead. Returns the AIS
    card's control so `download_ais` can open the same PDF/JSON dialog without the LLM."""
    try:
        found = tab.evaluate(_TAG_AIS_DOWNLOAD_JS)
    except PWError:
        found = None
    if not found:
        return None
    loc = tab.locator("[data-ais-dl='1']").first
    return loc if _visible(loc) else None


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
        opener = tab.locator("button", has_text=AIS_TIS_BUTTON_RE).first
        try:
            opener.wait_for(state="visible", timeout=20000)
        except PWTimeout:
            opener = None
        if opener is None:
            # Statement view (reached for non-current years): no single "Download AIS/TIS"
            # button; the AIS card has its own download control. Deterministic, no LLM needed.
            opener = find_ais_download_opener(tab)
            if opener is not None:
                log("  using the AIS statement-view download control")
        if opener is None:
            goal = ("Open the dialog that lists the AIS files to download as PDF or JSON. It used to "
                    "be the button 'Download AIS/TIS (F.Y. ...)'.")
            if not (assist and assist(tab, goal, lambda: _shown(find_row()))):
                log(dump_controls(tab))
                raise PortalStop("element_missing", '"Download AIS/TIS" button not found on the AIS page.')
        if opener is not None:
            log("  opening the Download AIS/TIS dialog")
            _click(opener)
            try:
                tab.get_by_role("button", name=DIALOG_DOWNLOAD_RE).first.wait_for(state="visible", timeout=10000)
            except PWTimeout:
                pass
            tab.wait_for_timeout(1500)
        offers = _ais_dialog_rows(tab)
        if offers:
            log("  the dialog offers: " + " | ".join(offers))
        row = find_row()

        button = None
        if not _visible(row):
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
        dl = await_download(tab, log, downloads, pages, ask_captcha=ask_captcha, captcha_tries=captcha_tries,
                            timeout_s=AIS_DOWNLOAD_TIMEOUT_MS / 1000, reclick=reclick if button is not None else None)
        if dl is not None:
            return dl
        log(dump_controls(tab))
        raise PortalStop("download_missing", "The AIS download did not start within 3 minutes.")
    finally:
        tab.remove_listener("download", on_download)
        tab.context.remove_listener("page", on_page)


def await_download(tab, log, downloads, pages, *, ask_captcha=None, captcha_tries=3, timeout_s=180,
                   reclick=None):
    """After a download click: wait for the file. A CAPTCHA goes to a person (ask_captcha) and
    is entered with ONE press of Proceed per answer; a plain OK confirmation is accepted;
    with no CAPTCHA and no file after 25 s, reclick() is called once. Returns the Download
    or None on timeout."""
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
            log(f"  the portal shows a CAPTCHA{' again (the last answer was rejected)' if answers > 1 else ''}; "
                "asking a person")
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
        if not reclicked and not captcha_seen and time.time() - started > 25:
            reclicked = True
            log("  no file after 25 s; the screen shows: " + _short(_body_text(tab, 2000)[-300:]))
            reclick()
    return None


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
    const visible = (el) => { const r = el.getBoundingClientRect();
        return r.width > 1 && r.height > 1 && getComputedStyle(el).visibility !== 'hidden'; };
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
        out.push({ i: out.length, text, tag: t.tagName.toLowerCase(), role: t.getAttribute('role') || '' });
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
    _settle(tab, 30000, 3000)
    # Its data loads after the tab switch; wait for a year or a download button to show.
    try:
        tab.wait_for_function("""() => /20\\d{2}\\s*-\\s*(?:20)?\\d{2}/.test(document.body.innerText)
                                   || [...document.querySelectorAll('button')]
                                        .some((b) => /download/i.test(b.innerText || ''))""", timeout=20000)
    except PWTimeout:
        pass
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
                return False
            _click(tab.locator(f"[data-fy-trigger='{target['i']}']").first)
        else:
            if not triggers:
                return False
            if fy_key(triggers[0]["text"]) != key:
                options = _open_fy_dropdown(tab, triggers[0]["i"])
                option = next((o for o in options if fy_key(o["text"]) == key), None)
                if not option:
                    _close_fy_dropdown(tab)
                    return False
                _click(tab.locator(f"[data-fy-opt='{option['i']}']").first)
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
            reclick = lambda: _click(btn) if _visible(btn) else None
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
