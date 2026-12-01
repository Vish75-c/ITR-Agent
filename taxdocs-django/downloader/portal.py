"""
Drive the Income Tax e-Filing portal with Playwright (Python port of the
Electron app's automation/downloader.js).

Flow, per assessee:
  1. Login       PAN -> secure access message -> password + consent -> dashboard
                 (handles "Dual login detected", retries "Request is not
                 authenticated", waits for a manually typed OTP if asked)
  2. DOB         passively read from the portal's own API responses / storage
  3. AIS         e-Filing menu -> AIS (new tab, ais.insight.gov.in)
  4. Every year  find the financial-year selector; for each year: select it
                 -> "Download AIS/TIS" -> AIS JSON (or PDF) row -> Download
  5. DOB again   if still unknown, open My Profile and read it from the page

Selectors are best-effort against the live portal, which changes from time to
time. Every step is logged; when a step fails the page's controls are dumped
to the log so the selector can be fixed.

This module does not import Django: it takes plain values and a `log`
callable, and returns a PortalResult.
"""
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Error as PWError
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

from . import dob as dobmod

LOGIN_URL = 'https://eportal.incometax.gov.in/iec/foservices/#/login'

LAUNCH_ARGS = [
    '--disable-blink-features=AutomationControlled',
    '--disable-features=IsolateOrigins,site-per-process',
]
IGNORE_DEFAULT_ARGS = ['--enable-automation']

# Hides the usual automation fingerprints. We use the real installed Chrome
# and do NOT override the user agent, so it matches the Mac it runs on.
INIT_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
Object.defineProperty(navigator, 'languages', { get: () => ['en-IN', 'en-US', 'en'] });
window.chrome = window.chrome || { runtime: {} };
"""

I = re.IGNORECASE
DUAL_LOGIN_RE = re.compile(r'dual login detected|session is currently active in another', I)
LOGOUT_PROMPT_RE = re.compile(r'sure you want to logout|disabled Back, Forward and Refresh', I)

MANUAL_FINISH_SECONDS = 15 * 60


class PortalError(Exception):
    pass


@dataclass
class PortalResult:
    saved: list = field(default_factory=list)    # Paths
    failed: list = field(default_factory=list)   # document names
    dob: str | None = None
    dob_source: str = ''


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def run(*, pan, password, fmt, out_dir: Path, known_dob='', log=print, on_dob=None) -> PortalResult:
    """Log in once and download AIS for every financial year into out_dir.
    result.failed lists the years (or 'AIS') that could not be downloaded."""
    out_dir.mkdir(parents=True, exist_ok=True)
    result = PortalResult()
    stamp = datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
    collector = DobCollector()

    with sync_playwright() as pw:
        browser = _launch(pw, log)
        context = browser.new_context(
            accept_downloads=True,
            viewport={'width': 1440, 'height': 860},
            locale='en-IN',
            timezone_id='Asia/Kolkata',
        )
        context.add_init_script(INIT_SCRIPT)
        context.on('response', collector.on_response)
        page = context.new_page()

        dob_reported = []

        def check_dob():
            """Scan for DOB and hand it to the caller the moment it is found,
            so it is kept even if a later step fails."""
            d = collector.scan([p for p in context.pages if not p.is_closed()])
            if d and not dob_reported:
                dob_reported.append(d)
                log(f'Date of birth found ({collector.source}): year {d[4:]}')
                if on_dob:
                    try:
                        on_dob(d)
                    except Exception as e:
                        log('  could not save date of birth: ' + _short(e))
            return d

        try:
            login(page, pan, password, log)
            check_dob()
            tab = open_ais_portal(context, page, log)
            download_ais_all_years(tab, fmt, pan, out_dir, stamp, result, log)
            if not check_dob() and not known_dob:
                read_dob_from_profile(page, collector, log)
                check_dob()

        except PortalError as e:
            log(f'Stopped: {e}')
            if not result.failed:
                result.failed.append('AIS' if not result.saved else 'remaining years')
        except Exception as e:
            log(f'Stopped on an unexpected error: {_short(e)}')
            dump_controls(page, log)
            if not result.failed:
                result.failed.append('AIS' if not result.saved else 'remaining years')
        finally:
            result.dob, result.dob_source = collector.found, collector.source
            try:
                if result.failed and not page.is_closed():
                    _wait_for_manual_finish(context, out_dir, result, log)
            except Exception as e:
                # Never lose files already saved because of this optional step.
                log('Manual-finish step failed: ' + _short(e))
            for closer in (context.close, browser.close):
                try:
                    closer()
                except Exception:
                    pass

    return result


def _launch(pw, log):
    try:
        return pw.chromium.launch(headless=False, channel='chrome',
                                  args=LAUNCH_ARGS, ignore_default_args=IGNORE_DEFAULT_ARGS)
    except PWError as e:
        log('Google Chrome not found, using bundled Chromium instead: ' + _short(e))
        return pw.chromium.launch(headless=False, args=LAUNCH_ARGS,
                                  ignore_default_args=IGNORE_DEFAULT_ARGS)


def _wait_for_manual_finish(context, out_dir, result, log):
    """Leave the browser open so the user can finish by hand. Any file they
    download in that window is saved into the assessee's folder."""
    log('Something failed, so the Chrome window is left open. You can finish the '
        'download there by hand; files you download are saved to the assessee folder. '
        'Close the Chrome window when you are done.')
    pending = []
    hooked = set()

    def hook(p):
        if id(p) not in hooked:
            hooked.add(id(p))
            # Must be a Python function: Playwright tags handlers with an
            # attribute, which a bound builtin like list.append can't take.
            p.on('download', lambda d: pending.append(d))

    for p in context.pages:
        hook(p)
    context.on('page', hook)

    deadline = time.time() + MANUAL_FINISH_SECONDS
    while time.time() < deadline:
        pages = [p for p in context.pages if not p.is_closed()]
        if not pages:
            break
        try:
            pages[0].wait_for_timeout(1000)
        except PWError:
            break
        while pending:
            d = pending.pop(0)
            try:
                target = out_dir / d.suggested_filename
                d.save_as(target)
                result.saved.append(target)
                log(f'Saved manual download {target.name}')
            except PWError as e:
                log('Could not save a manual download: ' + _short(e))
    log('Browser closed.')


# ---------------------------------------------------------------------------
# DOB detection (passive)
# ---------------------------------------------------------------------------

class DobCollector:
    """Collects the portal's own JSON API responses and looks for a DOB in
    them. Bodies are read later (not inside the event handler)."""

    URL_RE = re.compile(r'incometax\.gov\.in|insight\.gov\.in|tdscpc\.gov\.in', I)

    def __init__(self):
        self.responses = []
        self.found = None
        self.source = ''

    def on_response(self, resp):
        try:
            if self.found or len(self.responses) > 400:
                return
            if resp.request.resource_type not in ('xhr', 'fetch'):
                return
            if not self.URL_RE.search(resp.url):
                return
            if 'json' not in (resp.headers.get('content-type') or ''):
                return
            self.responses.append(resp)
        except Exception:
            pass

    def scan(self, pages):
        if self.found:
            return self.found
        while self.responses:
            r = self.responses.pop(0)
            try:
                d = dobmod.find_dob(r.json())
            except Exception:
                continue
            if d:
                self.found, self.source = d, 'portal data'
                return d
        for p in pages:
            if p.is_closed():
                continue
            try:
                values = p.evaluate("""() => {
                    const out = [];
                    for (const s of [window.sessionStorage, window.localStorage]) {
                        try { for (let i = 0; i < s.length; i++) out.push(s.getItem(s.key(i))); } catch (e) {}
                    }
                    return out;
                }""")
            except PWError:
                continue
            for v in values or []:
                d = dobmod.find_dob_in_json_text(v)
                if d:
                    self.found, self.source = d, 'portal session'
                    return d
        return None


def read_dob_from_profile(page, collector, log):
    """Fallback: open My Profile on the e-Filing portal and read DOB."""
    if page.is_closed():
        return None
    log('Looking up date of birth on the My Profile page')
    try:
        page.bring_to_front()
        dismiss_logout_prompt(page, log)
        profile_link = (page.get_by_role('link', name=re.compile(r'^\s*My Profile\s*$', I))
                        .or_(page.locator('a, button, [role="menuitem"]', has_text=re.compile(r'^\s*My Profile\s*$', I)))
                        .first)
        if not _visible(profile_link):
            opener = page.locator(
                '[id*="profile" i], [aria-label*="profile" i], [class*="profile" i] button, '
                '[class*="user-name" i], [class*="username" i]').first
            if _visible(opener):
                opener.click(timeout=5000)
                page.wait_for_timeout(800)
        if not _visible(profile_link):
            log('  My Profile link not found')
            return None
        profile_link.click(timeout=10000)
        _settle(page, 15000, 2500)
        d = collector.scan([page]) or dobmod.find_dob_in_text(_body_text(page))
        if d:
            if not collector.found:
                collector.found, collector.source = d, 'My Profile page'
            log('  date of birth found on My Profile')
        else:
            log('  date of birth not shown on My Profile')
        return d
    except Exception as e:
        log('  profile lookup failed: ' + _short(e))
        return None


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------

def login(page, pan, password, log):
    log('Opening login page')
    page.goto(LOGIN_URL, wait_until='domcontentloaded', timeout=60000)
    _settle(page, 30000, 2000)

    log('Entering PAN')
    pan_input = find_first_visible(page, [
        'input[placeholder*="user id" i]',
        'input[placeholder*="PAN" i]',
        'input[formcontrolname*="userid" i]',
        'input[formcontrolname*="loginid" i]',
        'input[id*="userid" i]',
        'input[name*="userid" i]',
        'input[type="text"]:not([disabled])',
    ], timeout=30000, log=log)
    if not pan_input:
        dump_controls(page, log)
        raise PortalError('Could not find the PAN / User ID box on the login page.')
    pan_input.click()
    pan_input.fill(pan)
    click_exact_button(page, 'Continue', log, timeout=10000)

    log('Waiting for password page')
    pwd = page.locator('input[type="password"]').first
    for _ in range(150):
        page.wait_for_timeout(200)
        handle_dual_login(page, log)
        if _visible(pwd):
            break
        text = _body_text(page, 1000)
        if re.search(r'does not exist|not registered|invalid pan', text, I):
            raise PortalError('The portal says this PAN is not registered or invalid.')
        if re.search(r'/login/sam', page.url, I) or re.search(r'secure access', text, I):
            click_exact_button(page, 'Continue', log)
    else:
        dump_controls(page, log)
        raise PortalError('The password page never appeared.')

    log('Entering password')
    pwd.fill(password)

    # Tick consent AFTER filling the password, otherwise Angular's form
    # validation can desync and Continue silently does nothing.
    consent = page.locator('input[type="checkbox"]:visible').first
    if _visible(consent):
        log('Ticking consent checkbox')
        try:
            consent.check(force=True, timeout=5000)
        except PWError:
            page.evaluate("""() => {
                const cb = document.querySelector('input[type="checkbox"]');
                if (cb && !cb.checked) cb.click();
            }""")

    log('Submitting login')
    submit_password_continue(page, pwd, log)

    log('Waiting for dashboard…')
    started = time.time()
    deadline = started + 60
    otp_noted = False
    while time.time() < deadline:
        handle_dual_login(page, log)
        if not re.search(r'/login(/|$)', page.url):
            break
        text = _body_text(page, 1000)
        if re.search(r'invalid password|incorrect password|password (is )?incorrect|'
                     r'invalid (user ?id|credentials)', text, I):
            raise PortalError('The portal rejected the password. Check it in Edit and try again.')
        if re.search(r'account (is )?locked|locked your account', text, I):
            raise PortalError('The portal says this account is locked.')
        if not otp_noted and time.time() - started > 8 and re.search(r'\bOTP\b|one time password', text, I):
            otp_noted = True
            deadline = time.time() + 300
            log('The portal seems to be asking for an OTP (extra login security is on for '
                'this account). Type the OTP in the Chrome window; waiting up to 5 minutes.')
        if re.search(r'already logged in|another session|concurrent session|active session|'
                     r'terminate.*session|wish to continue', text, I):
            log('Session prompt detected — confirming')
            if not any(click_exact_button(page, n, log, timeout=1500)
                       for n in ('Login Here', 'Continue', 'Yes', 'Proceed', 'OK')):
                click_button_by_name(page, re.compile(r'^(login here|continue|yes|proceed|ok)$', I), log)
            page.wait_for_timeout(800)
        else:
            page.wait_for_timeout(300)
    else:
        dump_controls(page, log)
        raise PortalError('Login did not complete — still on ' + page.url)

    try:
        page.wait_for_selector('#hamburgerOpen, a#AIS, a#e-File', timeout=10000)
    except PWTimeout:
        pass
    log('Login complete')


def submit_password_continue(page, pwd_input, log):
    """The portal sometimes shows 'Request is not authenticated' if Continue
    is clicked too soon after filling the form; a slower retry works."""
    wait_for_login_form_ready(page, log)
    for attempt in range(1, 4):
        if not click_exact_button(page, 'Continue', log, timeout=5000):
            log('  Continue did not click; pressing Enter in password field')
            try:
                pwd_input.press('Enter')
            except PWError:
                pass
        outcome = wait_for_login_submit_result(page)
        if outcome == 'submitted':
            return
        if attempt < 3:
            log('  portal showed "Request is not authenticated"; retrying slowly'
                if outcome == 'auth-error' else '  still on password page; retrying Continue')
            page.wait_for_timeout(2500)


def wait_for_login_form_ready(page, log):
    log('  waiting for login form to be ready')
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
    pwd = page.locator('input[type="password"]').first
    while time.time() < deadline:
        text = _body_text(page, 1000)
        if re.search(r'request is not authenticated', text, I):
            return 'auth-error'
        if DUAL_LOGIN_RE.search(text):
            return 'submitted'
        if not _visible(pwd) or not re.search(r'/login(/|$)', page.url):
            return 'submitted'
        page.wait_for_timeout(250)
    return 'pending'


def handle_dual_login(page, log):
    if not DUAL_LOGIN_RE.search(_body_text(page, 2000)):
        return False
    log('Dual login prompt detected; clicking Login Here')
    return click_exact_button(page, 'Login Here', log, timeout=10000)


def dismiss_logout_prompt(page, log):
    """The portal asks 'are you sure you want to logout' if back/refresh is
    triggered. Stay logged in by choosing No."""
    if not LOGOUT_PROMPT_RE.search(_body_text(page, 3000)):
        return False
    no = page.get_by_role('button', name=re.compile(r'^no$', I)).first
    if _visible(no):
        log('  dismissing logout prompt')
        _click(no)
        page.wait_for_timeout(800)
        return True
    return False


# ---------------------------------------------------------------------------
# AIS / TIS
# ---------------------------------------------------------------------------

AIS_TIS_BUTTON_RE = re.compile(r'Download AIS/TIS', I)


def open_ais_portal(context, page, log):
    log('Opening AIS')
    open_hamburger(page, log)
    ais_link = page.locator('a#AIS').first
    if not _visible(ais_link):
        dump_controls(page, log)
        raise PortalError('AIS menu link not visible.')

    tab = None
    try:
        with context.expect_page(timeout=20000) as new_page:
            ais_link.click(timeout=10000)
            # Optional "you will be redirected" confirmation.
            yes = page.get_by_role('button', name=re.compile(r'^yes$', I)).first
            try:
                yes.wait_for(state='visible', timeout=1500)
                log('  confirming AIS redirect')
                _click(yes)
            except PWTimeout:
                pass
        tab = new_page.value
    except PWTimeout:
        if re.search(r'ais\.insight\.gov\.in', page.url, I):
            tab = page
    if tab is None:
        raise PortalError('The AIS tab did not open.')

    _settle(tab, 20000, 2000)
    log('AIS tab URL: ' + tab.url)

    # First-time users see instructions / consent pages before the landing
    # page. Click through up to 3 of them.
    for step in range(3):
        if _visible(tab.locator('button', has_text=AIS_TIS_BUTTON_RE).first):
            break
        cta = tab.locator('button, a[role="button"]').filter(
            has_text=re.compile(r'proceed|continue|get started|i agree|accept|next|ok', I)).first
        if not _visible(cta):
            break
        label = (cta.text_content() or '').strip()[:40]
        log(f'  clicking "{label}" on AIS intermediate page')
        try:
            cta.click(timeout=10000)
        except PWError:
            pass
        _settle(tab, 15000, 1500)
    return tab


def download_ais_tis(tab, kind, fmt, pan, out_dir, stamp, log, fy=None):
    """In the 'Download AIS/TIS' dialog, download the <kind> <fmt> row.
    Falls back to PDF if the portal offers no JSON row for that document."""
    log(f'Downloading {kind} ({fmt})' + (f' for F.Y. {fy}' if fy else ''))
    long_name = {'AIS': 'Annual Information Statement', 'TIS': 'Taxpayer Information Summary'}[kind]
    # No \b after fmt: Playwright joins element texts without spaces, so the
    # row reads "...(AIS) - JSONDownload".
    row_re = re.compile(rf'(\({kind}\)|{long_name}).{{0,40}}{fmt}', I | re.S)
    action_re = re.compile(r'download|request', I)

    def find_row():
        return tab.locator('div, li, tr', has_text=row_re,
                           has=tab.get_by_role('button', name=action_re)).last

    row = find_row()
    if not _visible(row) and not _ais_dialog_open(tab):
        opener = tab.locator('button', has_text=AIS_TIS_BUTTON_RE).first
        if not _visible(opener):
            raise PortalError('"Download AIS/TIS" button not found on the AIS page.')
        log('  opening Download AIS/TIS dialog')
        _click(opener)
        try:
            tab.get_by_role('button', name=DIALOG_DOWNLOAD_RE).first.wait_for(state='visible', timeout=8000)
        except PWTimeout:
            pass
        _log_ais_dialog_rows(tab, log)
        row = find_row()

    if not _visible(row):
        if fmt == 'JSON':
            log(f'  the portal offers no {kind} JSON; downloading {kind} PDF instead')
            return download_ais_tis(tab, kind, 'PDF', pan, out_dir, stamp, log, fy)
        raise PortalError(f'Could not find the {kind} {fmt} row in the dialog.')

    button = row.get_by_role('button', name=re.compile(r'download', I)).first
    if not _visible(button):
        req = row.get_by_role('button', name=re.compile(r'request', I)).first
        if _visible(req):
            _click(req)
            tab.wait_for_timeout(1000)
            _confirm_ok(tab, log)
            _close_dialog(tab, log)
            raise PortalError(f'The portal prepares {kind} {fmt} on request. It has been '
                              f'requested; download again in a little while.')
        raise PortalError(f'No Download button in the {kind} {fmt} row.')

    # The portal can take over a minute to generate the file.
    with tab.expect_download(timeout=180000) as dl_info:
        log(f'  clicking {kind} {fmt} Download (the portal can take a minute or two)')
        _click(button)
        tab.wait_for_timeout(600)
        _confirm_ok(tab, log)
    dl = dl_info.value
    ext = Path(dl.suggested_filename).suffix.lower() or ('.json' if fmt == 'JSON' else '.pdf')
    year = f'FY{fy}_' if fy else ''
    target = out_dir / f'{pan}_{kind}_{year}{stamp}{ext}'
    dl.save_as(target)
    log(f'Saved {target.name}')
    # Leave the dialog open: the next document is downloaded from it too.
    return target


DIALOG_DOWNLOAD_RE = re.compile(r'^\s*download\s*$', I)


def _ais_dialog_open(tab) -> bool:
    """The dialog's rows each have a button labelled just "Download"; the
    page's opener is "Download AIS/TIS (F.Y. ...)", so it doesn't match."""
    return _visible(tab.get_by_role('button', name=DIALOG_DOWNLOAD_RE).first)


def _log_ais_dialog_rows(tab, log):
    try:
        rows = tab.evaluate("""() => [...document.querySelectorAll('button')]
            .filter((b) => /^\\s*download\\s*$/i.test(b.innerText || ''))
            .map((b) => {
                let el = b.parentElement;
                for (let i = 0; i < 4 && el && (el.innerText || '').trim().length <= 'Download'.length; i++) {
                    el = el.parentElement;
                }
                return ((el && el.innerText) || '').replace(/\\s+/g, ' ').replace(/download\\s*$/i, '').trim().slice(0, 90);
            })""")
        if rows:
            log('  dialog offers: ' + ' | '.join(rows))
    except PWError:
        pass


# --- Every financial year ----------------------------------------------------
#
# The AIS page shows one financial year at a time; the opener button reads
# "Download AIS/TIS (F.Y. 2026-27)". The exact year selector on the live
# portal hasn't been seen yet, so it is found by looking for a control whose
# text is a year like "2025-26": a native <select>, a custom dropdown
# (Angular Material / ng-select / Bootstrap), or one button/tab per year.

FY_RE = re.compile(r'(20\d{2})\s*-\s*(?:20)?(\d{2})(?!\d)')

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
        let t = el;
        for (let i = 0; i < 5 && t && !interactive(t); i++) t = t.parentElement;
        if (!t || !interactive(t) || seen.has(t)) continue;
        const text = (t.innerText || t.value || '').replace(/\\s+/g, ' ').trim();
        if (/download ais|download tis/i.test(text) || text.length > 80) continue;  // the opener / long text
        seen.add(t);
        t.setAttribute('data-fy-trigger', String(out.length));
        out.push({ i: out.length, text, tag: t.tagName.toLowerCase(), role: t.getAttribute('role') || '' });
    }
    return out;
}"""

_TAG_FY_OPTIONS_JS = """(exclude) => {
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
    m = FY_RE.search(text or '')
    return f'{m[1]}-{m[2]}' if m else None


def current_fy(tab):
    """The year the page is showing, read from the opener button."""
    opener = tab.locator('button', has_text=AIS_TIS_BUTTON_RE).first
    try:
        return fy_key(opener.inner_text(timeout=2000))
    except PWError:
        return None


def find_fy_picker(tab, log):
    """Return a picker dict: {'kind': 'select'|'dropdown'|'buttons', 'years': [...]}
    with years newest first, or None if no year selector is found."""
    # 1. Native <select>.
    for sel in tab.locator('select').all():
        if not _visible(sel):
            continue
        labels = [t.strip() for t in sel.locator('option').all_inner_texts()]
        years = {fy_key(t): t for t in labels if fy_key(t)}
        if years:
            return {'kind': 'select', 'locator': sel, 'labels': years, 'years': _newest_first(years)}

    try:
        triggers = tab.evaluate(_TAG_FY_TRIGGERS_JS)
    except PWError:
        triggers = []

    # 2. One button / tab per year, all visible at once.
    keys = {fy_key(t['text']) for t in triggers}
    if len(keys) >= 2:
        return {'kind': 'buttons', 'years': _newest_first({k: 1 for k in keys if k})}

    # 3. A custom dropdown: open it and read its options.
    for t in triggers:
        options = _open_fy_dropdown(tab, t['i'])
        _close_fy_dropdown(tab)
        years = {fy_key(o['text']): o['text'] for o in options if fy_key(o['text'])}
        if years:
            return {'kind': 'dropdown', 'years': _newest_first(years)}
    return None


def _newest_first(years: dict):
    return sorted(years, key=lambda k: int(k[:4]), reverse=True)


def _open_fy_dropdown(tab, trigger_index):
    trig = tab.locator(f'[data-fy-trigger="{trigger_index}"]').first
    try:
        trig.click(timeout=5000)
    except PWError:
        return []
    tab.wait_for_timeout(900)
    try:
        return tab.evaluate(_TAG_FY_OPTIONS_JS, None)
    except PWError:
        return []


def _close_fy_dropdown(tab):
    try:
        tab.keyboard.press('Escape')
        tab.wait_for_timeout(400)
    except PWError:
        pass


def select_fy(tab, picker, key, log) -> bool:
    """Switch the page to financial year `key`. Returns True when the page
    confirms it (or can't say), False when it clearly shows another year."""
    if picker['kind'] == 'select':
        try:
            picker['locator'].select_option(label=picker['labels'][key])
        except PWError as e:
            log('  could not pick the year: ' + _short(e))
            return False
    else:
        try:
            triggers = tab.evaluate(_TAG_FY_TRIGGERS_JS)
        except PWError:
            triggers = []
        if picker['kind'] == 'buttons':
            target = next((t for t in triggers if fy_key(t['text']) == key), None)
            if not target:
                return False
            _click(tab.locator(f'[data-fy-trigger="{target["i"]}"]').first)
        else:
            if not triggers:
                return False
            if fy_key(triggers[0]['text']) != key:
                options = _open_fy_dropdown(tab, triggers[0]['i'])
                option = next((o for o in options if fy_key(o['text']) == key), None)
                if not option:
                    _close_fy_dropdown(tab)
                    return False
                _click(tab.locator(f'[data-fy-opt="{option["i"]}"]').first)
    _settle(tab, 20000, 1500)
    # Wait for the opener's "(F.Y. ...)" to follow the selection.
    shown = current_fy(tab)
    for _ in range(20):
        if shown in (None, key):
            break
        tab.wait_for_timeout(500)
        shown = current_fy(tab)
    if shown not in (None, key):
        log(f'  the page still shows F.Y. {shown}, not {key}')
        return False
    return True


def download_ais_all_years(tab, fmt, pan, out_dir, stamp, result, log):
    _close_dialog(tab, log)
    picker = find_fy_picker(tab, log)
    if not picker:
        fy = current_fy(tab)
        log('Could not find a financial-year selector on the AIS page, so only the year '
            f'it shows (F.Y. {fy or "?"}) can be downloaded. Details for fixing this:')
        log_fy_diagnostics(tab, log)
        try:
            result.saved.append(download_ais_tis(tab, 'AIS', fmt, pan, out_dir, stamp, log, fy))
        except Exception as e:
            log(f'AIS download failed: {_short(e)}')
            dump_controls(tab, log)
            result.failed.append(f'F.Y. {fy}' if fy else 'AIS')
        result.failed.append('other years (year selector not found)')
        _close_dialog(tab, log)
        return

    years = picker['years']
    log(f'Found {len(years)} financial years: {", ".join(years)} ({picker["kind"]}). '
        f'Each can take a minute or two.')
    for n, key in enumerate(years, 1):
        log(f'[{n}/{len(years)}] F.Y. {key}')
        try:
            _close_dialog(tab, log)
            if not select_fy(tab, picker, key, log):
                raise PortalError(f'could not switch the page to F.Y. {key}')
            result.saved.append(download_ais_tis(tab, 'AIS', fmt, pan, out_dir, stamp, log, key))
        except Exception as e:
            log(f'F.Y. {key} failed: {_short(e)}')
            dump_controls(tab, log)
            result.failed.append(f'F.Y. {key}')
    _close_dialog(tab, log)


def log_fy_diagnostics(tab, log):
    """List every visible piece of text that looks like a financial year, and
    the dropdown-like controls on the page, so the selector can be fixed."""
    try:
        info = tab.evaluate("""() => {
            const FY = /20\\d{2}\\s*-\\s*(?:20)?\\d{2}(?!\\d)/;
            const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 1 && r.height > 1; };
            const desc = (el) => [el.tagName.toLowerCase(), el.getAttribute('role') || '', el.id || '',
                String(el.className || '').slice(0, 60)].filter(Boolean).join(' ');
            const years = [], drops = [];
            for (const el of document.querySelectorAll('body *')) {
                const own = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ').trim();
                if (FY.test(own) && vis(el)) years.push(desc(el) + ' :: ' + own.slice(0, 80) + ' :: parent ' + desc(el.parentElement));
            }
            for (const el of document.querySelectorAll('select, mat-select, ng-select, p-dropdown, [role="combobox"], [role="listbox"], [aria-haspopup], [class*="dropdown" i], [class*="select" i]')) {
                if (vis(el)) drops.push(desc(el) + ' :: ' + (el.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 80));
            }
            return { years: years.slice(0, 40), drops: drops.slice(0, 40) };
        }""")
    except PWError:
        return
    log('  text that looks like a year:')
    for y in info['years']:
        log('    ' + y)
    log('  dropdown-like controls:')
    for d in info['drops']:
        log('    ' + d)


def _confirm_ok(tab, log):
    ok = tab.get_by_role('button', name=re.compile(r'^ok$', I)).first
    if _visible(ok):
        log('  confirming')
        _click(ok)


def _close_dialog(tab, log):
    close = (tab.locator('button, [role="button"]', has_text=re.compile(r'^\s*[×x]\s*$', I))
             .or_(tab.locator('[aria-label*="close" i], .close, .btn-close, '
                              '[data-dismiss="modal"], [data-bs-dismiss="modal"]')).first)
    if _visible(close):
        _click(close, timeout=5000)
        tab.wait_for_timeout(500)
    if _ais_dialog_open(tab):
        try:
            tab.keyboard.press('Escape')
            tab.wait_for_timeout(500)
        except PWError:
            pass


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------

def open_hamburger(page, log):
    dismiss_logout_prompt(page, log)
    if _visible(page.locator('a#AIS, a#e-File, a#Services, a#Dashboard').first):
        return True
    for sel in ('#hamburgerOpen', 'button[aria-label*="main menu" i]', 'button[aria-label*="menu" i]',
                '[role="button"][aria-label*="menu" i]', '.hamburger', '.hamburger-menu'):
        btn = page.locator(sel).first
        if _visible(btn):
            log(f'  opening menu ({sel})')
            try:
                btn.click()
            except PWError:
                pass
            page.wait_for_timeout(1000)
            menu = page.locator('a#AIS, a#e-File, a, button, [role="menuitem"]').filter(
                has_text=re.compile(r'AIS|e-File|Services|Pending Actions|Dashboard', I)).first
            if _visible(menu):
                return True
    dump_controls(page, log)
    raise PortalError('Could not open the e-Filing portal menu.')


def find_first_visible(page, selectors, timeout=30000, log=None):
    joined = ', '.join(selectors)
    try:
        page.wait_for_selector(joined, state='visible', timeout=timeout)
    except PWTimeout:
        return None
    for sel in selectors:
        loc = page.locator(sel).first
        if _visible(loc):
            return loc
    return page.locator(joined).first


def click_exact_button(page, name, log, timeout=5000):
    btn = page.get_by_role('button', name=name, exact=True).first
    try:
        btn.wait_for(state='visible', timeout=timeout)
        log(f'  clicking {name}')
        btn.click(timeout=timeout)
        return True
    except PWError:
        return False


def click_button_by_name(page, name_re, log):
    for c in (page.get_by_role('button', name=name_re).first,
              page.locator('button', has_text=name_re).first,
              page.locator('input[type="submit"]').first):
        if _visible(c):
            label = ((c.text_content() or '').strip() or '(submit)')[:40]
            log(f'  clicking {label}')
            try:
                c.click()
            except PWError:
                pass
            return True
    return False


def dump_controls(page, log):
    """Log the visible controls on the page, to help fix a broken selector.
    Never includes the values typed into input boxes (that would leak the
    password into the log)."""
    try:
        if page.is_closed():
            return
        info = page.evaluate("""() => {
            const out = [];
            const sel = 'input, button, a, [role="button"], [role="menuitem"], select';
            for (const el of document.querySelectorAll(sel)) {
                const r = el.getBoundingClientRect();
                if (r.width === 0 && r.height === 0) continue;
                const type = (el.getAttribute('type') || '').toLowerCase();
                const isButtonInput = el.tagName === 'INPUT' && ['button', 'submit', 'reset'].includes(type);
                const text = el.tagName === 'INPUT' ? (isButtonInput ? el.value : '') : (el.innerText || '');
                out.push([el.tagName.toLowerCase(), type, el.id || '', el.getAttribute('placeholder') || '',
                          el.getAttribute('aria-label') || '', text.trim().replace(/\\s+/g, ' ').slice(0, 80)]);
                if (out.length >= 150) break;
            }
            return { url: location.href, controls: out };
        }""")
    except PWError as e:
        log('  (could not list page controls: ' + _short(e) + ')')
        return
    log('--- Page controls (for troubleshooting) ---')
    log('URL: ' + info['url'])
    for c in info['controls']:
        log('  ' + ' | '.join(x for x in c if x))
    log('--- end ---')


def _visible(locator) -> bool:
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
        page.wait_for_load_state('networkidle', timeout=network_timeout)
    except PWTimeout:
        pass
    page.wait_for_timeout(extra_ms)


def _body_text(page, timeout=2000) -> str:
    try:
        return page.locator('body').inner_text(timeout=timeout)
    except PWError:
        return ''


def _short(e) -> str:
    return str(e).split('\n')[0][:300]
