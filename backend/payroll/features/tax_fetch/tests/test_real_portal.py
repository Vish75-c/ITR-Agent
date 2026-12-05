"""The live-portal route (real_portal.py) against a FAKE e-Filing site.

Every request to eportal.incometax.gov.in / ais.insight.gov.in is answered by Playwright's
request interception with the small pages below; nothing reaches the real portal. The fake
reproduces what taxdocs-django meets on the live site: "Request is not authenticated" on the
first password submit, a "Dual login detected" prompt, AIS opening in a new tab, and an
encrypted (base64) AIS JSON.
"""

import base64
import time

import pytest

from payroll.features.tax_fetch import AgentConfig, AgentStopped, Credentials, TaxPortalAgent
from payroll.features.tax_fetch.checks import CheckFailed, check_ais_download
from payroll.features.tax_fetch.navigator import Decision
from payroll.features.tax_fetch.real_portal import fy_key

LOGIN_URL = "https://eportal.incometax.gov.in/iec/foservices/#/login"
PAN = "ABCDE1234F"
ENCRYPTED_AIS = base64.b64encode(bytes(range(256)) * 20).decode()

EFILING_HTML = """<!doctype html><html><body><div id="app"></div><script>
const app = document.getElementById('app');
let submits = 0;
const WRONG = %(wrong)s;
const CARDS_DELAY = %(cards_delay)s;   // ms before the filing cards appear (-1: never); the heading shows first
let cardsShown = false;
function loginPan() {
  app.innerHTML = '<input type="text" placeholder="PAN/ Aadhaar/ Other User ID" id="panAdhaarUserId">'
    + '<button id="c1">%(continue_label)s</button>';
  document.getElementById('c1').onclick = loginPassword;
}
function loginPassword() {
  location.hash = '#/login/password';
  app.innerHTML = '<p>Please confirm your secure access message</p>'
    + '<input type="checkbox" id="sam"><input type="password" id="pwd">'
    + '<div id="msg"></div><button id="c2">Continue</button>';
  document.getElementById('c2').onclick = () => {
    submits += 1;
    if (WRONG) { document.getElementById('msg').innerText = 'Invalid Password'; return; }
    if (submits === 1) { document.getElementById('msg').innerText = 'Request is not authenticated'; return; }
    app.innerHTML = '<p>Dual Login Detected</p><button id="lh">Login Here</button>';
    document.getElementById('lh').onclick = dashboard;
  };
}
const HEADER = '<div class="hdr"><span>AARAV SHARMA</span><span>Individual</span></div>';
function dashboard() {
  location.hash = '#/dashboard';
  app.innerHTML = HEADER + '<button id="hamburgerOpen">Menu</button>'
    + '<nav id="menu" style="display:none"><a id="%(ais_id)s" href="#">AIS</a>'
    + '<a id="e-File" href="#" aria-haspopup="true">%(efile)s</a>'
    + '<div id="sub" style="display:none"><a href="#" id="itr" aria-haspopup="true">Income Tax Returns</a>'
    + '<div id="sub2" style="display:none"><a href="#" id="vfr">View Filed Returns</a></div></div></nav>'
    + '<p>Welcome back. Your PAN ABCDE1234F is linked with Aadhaar.</p>';
  document.getElementById('hamburgerOpen').onclick = () => { document.getElementById('menu').style.display = 'block'; };
  // Parents open their dropdowns on hover and NAVIGATE on click (like the real portal),
  // so clicking e-File would wrongly go to "File Income Tax Return".
  const ef = document.getElementById('e-File'), itr = document.getElementById('itr');
  ef.onmouseenter = () => { document.getElementById('sub').style.display = 'block'; };
  ef.onclick = (e) => { e.preventDefault(); location.hash = '#/dashboard/fileIncomeTaxReturn'; };
  itr.onmouseenter = () => { document.getElementById('sub2').style.display = 'block'; };
  itr.onclick = (e) => { e.preventDefault(); location.hash = '#/dashboard/fileIncomeTaxReturn'; };
  document.getElementById('vfr').onclick = (e) => { e.preventDefault(); filedReturns(); };
  document.getElementById('%(ais_id)s').onclick = (e) => {
    e.preventDefault(); window.open('%(ais_url)s');
  };
}
const CARDS = [
  {ay: '2026-27', ack: '414818620120726', date: 'Jul 12, 2026', docs: ['Form', 'Receipt', 'JSON']},
  {ay: '2025-26', ack: '637984240110825', date: 'Aug 11, 2025', docs: ['Form', 'Receipt', 'JSON']},
  {ay: '2024-25', ack: '711291240140724', date: 'Jul 14, 2024', docs: ['Form', 'Receipt']},
];
let shown = 2, fileClicks = 0;
function card(c) {
  return '<div class="card"><div class="head">A.Y. ' + c.ay + '</div><div class="body">'
    + '<div>Filing Type<br>Original</div><div>Successfully e-verified<br>' + c.date + '</div>'
    + '<div>ITR : ITR-2<br>Acknowledgement No : ' + c.ack + '<br>Filing Date : ' + c.date + '</div>'
    + c.docs.map((d) => '<button class="dl" data-ay="' + c.ay + '" data-doc="' + d + '">Download ' + d + '</button>').join('')
    + '</div></div>';
}
function filedReturns() {
  location.hash = '#/dashboard/itrStatus/viewFiledReturns';
  if (CARDS_DELAY && !cardsShown) {
    app.innerHTML = HEADER + '<h1>View Filed Returns</h1><p>17 Filings till date</p><p>Loading...</p>';
    if (CARDS_DELAY > 0) setTimeout(() => { cardsShown = true; filedReturns(); }, CARDS_DELAY);
    return;
  }
  app.innerHTML = HEADER + '<h1>View Filed Returns</h1><p>17 Filings till date</p>'
    + CARDS.slice(0, shown).map(card).join('')
    + '<p>1 - ' + shown + ' of ' + shown + ' Items · 1 of 1 pages</p>'
    + (shown < CARDS.length ? '<button id="more">View More</button>' : '');
  const more = document.getElementById('more');
  if (more) more.onclick = () => { shown = CARDS.length; filedReturns(); };
  document.querySelectorAll('button.dl').forEach((b) => b.onclick = () => {
    fileClicks += 1;
    const json = b.dataset.doc === 'JSON';
    const body = json ? JSON.stringify({PAN: 'ABCDE1234F', AssessmentYear: b.dataset.ay.slice(0, 4)})
                      : Uint8Array.from(atob(PDF_B64_VALUE), (ch) => ch.charCodeAt(0));
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([body], {type: json ? 'application/json' : 'application/pdf'}));
    a.download = b.dataset.doc + '_' + b.dataset.ay + (json ? '.json' : '.pdf');
    document.body.appendChild(a); a.click();
  });
}
loginPan();
</script></body></html>"""

AIS_HTML = """<!doctype html><html><body>
<div class="header-profile"><button>AARAV SHARMA ABCDE1234F</button></div>
<button id="open">OPENER_LABEL</button>
YEAR_SELECT
<div id="dlg" style="opacity:0">
  <div class="row"><span>Annual Information Statement (AIS - Form 168) - PDF</span><button id="dp">Download</button></div>
  <div class="row"><span>Annual Information Statement (AIS - Form 168) - JSON (for AIS Utility)</span>
    <button id="dj">Download</button></div>
</div>
<div id="cap" class="modal-content" style="display:none">
  <p>Please download JSON file only if you wish to view your AIS data on the utility</p>
  <div class="captcha-box"><img id="pic" alt="" src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==" width="200" height="50">
    <input type="text" id="captchaInput"></div>
  <div id="caperr"></div>
  <button id="cancel">Cancel</button><button id="proceed">Proceed</button>
</div>
<script>
let opened = false;  // like the live portal: the dialog is in the page, faded out, until opened
let proceeds = 0, picture = 1, fyTag = '';
const fySelect = document.getElementById('fy');
if (fySelect) fySelect.onchange = () => {   // the page then shows that year (and its own file)
  document.getElementById('open').innerText = 'Download AIS/TIS (F.Y. ' + fySelect.value + ')';
  fyTag = btoa(fySelect.value);
};
document.getElementById('open').onclick = () => { opened = true; document.getElementById('dlg').style.opacity = 1; };
// The AIS PDF downloads straight away (no CAPTCHA). window.AIS_PDF_BROKEN: an HTML error page instead.
document.getElementById('dp').onclick = () => {
  if (!opened) return;
  if (window.AIS_PDF_TOO_LARGE === true) {     // live portal, large AIS (run #100): no file, an error
    const err = document.createElement('div');
    err.className = 'dlerr';
    err.textContent = 'Error : Unable to generate PDF as data is too large. Please go via AIS Utility.';
    document.getElementById('dp').parentElement.after(err);
    return;
  }
  const bad = window.AIS_PDF_BROKEN === true;
  const body = bad ? '<html>Service unavailable</html>' : Uint8Array.from(atob(AIS_PDF_B64), (ch) => ch.charCodeAt(0));
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([body], {type: bad ? 'text/html' : 'application/pdf'}));
  a.download = 'ABCDE1234F_AIS.pdf'; document.body.appendChild(a); a.click();
};
document.getElementById('dj').onclick = () => {
  if (!opened) return;
  if (window.AIS_PDF_ERROR_STICKY !== true) {
    document.querySelectorAll('.dlerr').forEach((e) => e.remove());   // a new action clears the old error
  }
  document.getElementById('cap').style.display = 'block';
};
document.getElementById('proceed').onclick = () => {
  proceeds += 1;
  if (document.getElementById('captchaInput').value !== '2CJFN') {
    picture += 1;   // the portal shows a new picture after a wrong answer
    document.getElementById('pic').src = document.getElementById('pic').src.split('#')[0] + '#' + picture;
    document.getElementById('caperr').innerText = 'Invalid captcha. Please try again.';
    return;
  }
  document.getElementById('cap').style.display = 'none';
  if (window.AIS_JSON_QUEUED === true) {   // large AIS: queued for later delivery (run #101)
    const msg = document.createElement('div');
    msg.textContent = 'Success : Since the file is large, your download request has been submitted '
      + 'successfully (Reference ID: 212202615109881). The requested file will be available shortly '
      + 'under Activity History.';
    document.body.appendChild(msg);
    return;
  }
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([%(blob)r + fyTag], {type: 'application/json'}));
  a.download = 'ABCDE1234F_AIS.json'; document.body.appendChild(a); a.click();
};
</script></body></html>""".replace("%(blob)r", repr(ENCRYPTED_AIS))


# Some accounts: the Instructions page has no download and no year; both are on the
# "AIS 💡" tab next to "Instructions". The top menu's "AIS" item only reloads Instructions.
TABS_HTML = """<nav class="top"><a href="#">Home</a><a href="#" id="top-ais">AIS</a><a href="#">Help</a></nav>
<span>Home</span> &gt; <span>AIS</span>
<ul class="nav-tabs"><li><a href="#" id="t-ins">Instructions</a></li><li><a href="#" id="t-ais">TAB_LABEL</a></li></ul>
<div id="instructions"><h1>AIS Instructions</h1><p>Download Annual Information Statement (PDF/ JSON)</p></div>
<div id="pane" style="display:none">PANE</div>
<script>
document.getElementById('t-ais').onclick = (e) => {
  e.preventDefault();
  document.getElementById('instructions').style.display = 'none';
  setTimeout(() => { document.getElementById('pane').style.display = 'block'; }, PANE_DELAY);   // data loads
};
document.getElementById('top-ais').onclick = (e) => {
  e.preventDefault();
  if (TOP_RESETS) {          // the live top-menu 'AIS' link goes back to the Instructions view
    document.getElementById('pane').style.display = 'none';
    document.getElementById('instructions').style.display = 'block';
  }
};
</script>"""


def _blank_pdf_b64():
    import io

    from pypdf import PdfWriter
    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    w.write(buf)
    return base64.b64encode(buf.getvalue()).decode()


EFILING_HTML = EFILING_HTML.replace("PDF_B64_VALUE", repr(_blank_pdf_b64()))
AIS_HTML = AIS_HTML.replace("AIS_PDF_B64", repr(_blank_pdf_b64()))


ACCESS_STUCK_HTML = """<!doctype html><html><body><script>
// Like the live portal: the handover call fails, then the message shows (Ok closes the tab).
fetch('https://ais.insight.gov.in/portal/api/handover').then((r) => r.text()).finally(() => setTimeout(() => {
  document.body.innerHTML = '<div role="dialog"><p>It seems there is a network issue currently. Please '
    + 'navigate to AIS again, or try again after some time.</p><button onclick="window.close()">Ok</button></div>';
}, 300));
</script></body></html>"""
ACCESS_SILENT_HTML = """<!doctype html><html><body><p>Please wait...</p></body></html>"""
ACCESS_OK_HTML = """<!doctype html><html><body><p>Please wait...</p><script>
setTimeout(() => { location.href = 'https://ais.insight.gov.in/complianceportal/ais/home'; }, 300);
</script></body></html>"""


def _route(agent, wrong_password=False, efile="e-File", ais_id="AIS", opener="Download AIS/TIS (F.Y. 2026-27)", years=None,
           tabs=False, tab_label="AIS 💡", card_html=None, extra_html="", cards_delay_ms=0,
           pane_delay_ms=300, top_ais_resets=False, continue_label="Continue", later_ais_normal=False,
           ais_access_stuck=None, access_silent=False):
    """ais_id / opener: rename the AIS menu link or the dialog button, as a portal redesign would.
    years: give the AIS page a financial-year <select> (the first is the one shown).
    tabs: put the download and the years on the "AIS 💡" tab, not on Instructions.
    card_html: the live statement view instead -- TIS and AIS cards with icon controls, no
    "Download AIS/TIS" button (the element with id="open" opens the download dialog).
    extra_html: added to the AIS page as is (e.g. a <script> that changes how it behaves).
    later_ais_normal: only the FIRST load of the AIS site gets card_html/extra_html; later
    loads (AIS opened again) get the plain page with its "Download AIS/TIS" button.
    ais_access_stuck: AIS opens on /portal/access; the first N loads of it stay there with a
    dialog whose "Ok" closes the tab (live portal, run #121), later loads hand over to the
    statement page. 0 hands over at once. access_silent: the stuck loads show no message."""
    efiling = EFILING_HTML % {"wrong": "true" if wrong_password else "false", "ais_id": ais_id, "efile": efile,
                              "cards_delay": int(cards_delay_ms), "continue_label": continue_label,
                              "ais_url": "https://ais.insight.gov.in/portal/access" if ais_access_stuck is not None
                              else "https://ais.insight.gov.in/complianceportal/ais/home"}
    select = ('<label>Financial Year <select id="fy">'
              + "".join(f"<option>{y}</option>" for y in years) + "</select></label>") if years else ""
    head = (card_html if card_html is not None else f'<button id="open">{opener}</button>\n{select}') + extra_html
    if tabs:
        head = (TABS_HTML.replace("PANE_DELAY", str(int(pane_delay_ms))).replace("PANE", head)
                .replace("TAB_LABEL", tab_label).replace("TOP_RESETS", "true" if top_ais_resets else "false"))
    ais = AIS_HTML.replace('<button id="open">OPENER_LABEL</button>\nYEAR_SELECT', head)
    plain_ais = AIS_HTML.replace('<button id="open">OPENER_LABEL</button>\nYEAR_SELECT',
                                 f'<button id="open">{opener}</button>\n{select}')
    ais_loads, access_loads = [], []

    def handle(route):
        url = route.request.url
        if "ais.insight.gov.in/portal/access" in url:
            access_loads.append(url)
            stuck = len(access_loads) <= ais_access_stuck
            body = (ACCESS_SILENT_HTML if access_silent else ACCESS_STUCK_HTML) if stuck else ACCESS_OK_HTML
            return route.fulfill(status=200, content_type="text/html", body=body)
        if "ais.insight.gov.in/portal/api/handover" in url:
            return route.fulfill(status=503, content_type="application/json",
                                 body='{"error":"Service Unavailable","token":"eyJhbGciOiJIUzI1NiJ9abcdefghijklmnop"}')
        if "ais.insight.gov.in" in url:
            ais_loads.append(url)
            body = plain_ais if later_ais_normal and len(ais_loads) > 1 else ais
            return route.fulfill(status=200, content_type="text/html", body=body)
        if "eportal.incometax.gov.in" in url:
            return route.fulfill(status=200, content_type="text/html", body=efiling)
        return route.abort()      # nothing else may be fetched

    agent._context.route("**/*", handle)


class Person:
    """Stands in for the staff member answering the 'Needs you' inbox."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked = []

    def __call__(self, kind, prompt, image):
        self.asked.append((kind, image))
        return self.answers.pop(0)


class ScriptedClaude:
    """Stands in for the Claude navigator: clicks the on-screen element whose text is one of
    `pick` (the LAST listed wins, so a path like ["e-File", "Income Tax Returns", "View Filed
    Returns"] goes deeper as items appear). say_done_first: answer "done" on the first turn."""

    def __init__(self, pick=None, say_done_first=False):
        self.picks = [pick] if isinstance(pick, str) else list(pick or [])
        self.say_done_first = say_done_first
        self.calls = []

    def decide(self, goal, page_text, elements, history=(), tabs=()):
        self.calls.append((goal, page_text, elements))
        if self.say_done_first and len(self.calls) == 1:
            return Decision(action="done", element=None, reason="looks done")
        for want in reversed(self.picks):
            for e in elements:
                if e.text.strip().lower() == want.lower():
                    return Decision(action="click", element=e.ref, reason=f"'{e.text}' fits the goal")
        return Decision(action="unsure", element=None, reason="nothing fits")


def _claude_saw(claude):
    return " ".join(t + " ".join(e.text + " ".join(e.options) for e in els) for _, t, els in claude.calls)


def _agent(tmp_path, person=None, navigator=None, ais_docs=("json",), **cfg):
    # These tests are about the route and a person answering the CAPTCHA: on a live portal
    # the default mode now reads it with ddddocr first (test_captcha_dddd.py covers that).
    cfg.setdefault("captcha_mode", "human")
    # JSON only: these tests are about the route; all three documents are covered by
    # test_filed_returns_all_three_documents_when_configured.
    config = AgentConfig(portal_url=LOGIN_URL, headless=True, media_dir=tmp_path / "media",
                         screenshot_dir=tmp_path / "screens", stealth=False, return_docs=("json",),
                         ais_docs=ais_docs, **cfg)
    agent = TaxPortalAgent(config, ask_human=person, navigator=navigator)
    agent.start()
    return agent


def test_login_survives_a_renamed_continue_button_deterministically(tmp_path):
    # Phase 2 hardening: the portal renames "Continue" to "Proceed". The deterministic advance
    # click matches the synonym and logs in with no LLM help.
    person = Person("2CJFN")
    agent = _agent(tmp_path, person)
    try:
        _route(agent, continue_label="Proceed")
        agent.login(Credentials(PAN, "s3cret-Pass"))
        assert agent.page.url.endswith("#/dashboard")
    finally:
        agent.close()
    assert agent.llm_steps == 0                       # deterministic: the fixed route handled it
    assert any("clicking Continue" in s["detail"] for s in agent.steps)


def test_login_retries_ef500023_handles_dual_login_and_fetches_encrypted_ais(tmp_path):
    person = Person("2CJFN")
    agent = _agent(tmp_path, person)
    try:
        _route(agent)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        assert agent.page.url.endswith("#/dashboard")
        assert agent.portal_name == "AARAV SHARMA"        # read from the e-Filing header (above "Individual")
        details = " ".join(s["detail"] for s in agent.steps)
        assert "Request is not authenticated" in details and "Login Here" in details
        assert "s3cret-Pass" not in details and PAN not in details

        saved = agent.fetch_ais()
        proceeds = agent._ais_tab.evaluate("proceeds")
    finally:
        agent.close()
    assert [k for k, _ in person.asked] == ["captcha"]
    assert person.asked[0][1][:8] == b"\x89PNG\r\n\x1a\n"      # the CAPTCHA picture went to the person
    assert proceeds == 1                                      # Proceed pressed once, never on its own
    assert saved.period == "FY2026-27"
    assert saved.details["encrypted"] is True
    stored = (tmp_path / "media" / PAN / "FY2026-27")
    assert [p.read_text() for p in stored.glob("AIS_*.json")] == [ENCRYPTED_AIS]


def test_large_ais_queued_for_activity_history_is_reported_not_waited_out(tmp_path):
    # Run #101: the CAPTCHA is accepted but the portal queues the large file for later delivery
    # under Activity History. The agent reports it (with the reference id) instead of waiting 3 min.
    import time
    person = Person("2CJFN")
    agent = _agent(tmp_path, person)
    t0 = time.monotonic()
    try:
        _route(agent, extra_html="<script>window.AIS_JSON_QUEUED = true;</script>")
        agent.login(Credentials(PAN, "s3cret-Pass"))
        with pytest.raises(AgentStopped) as e:
            agent.fetch_ais()
    finally:
        agent.close()
    assert e.value.code == "ais_queued" and "Activity History" in e.value.message
    assert "212202615109881" in e.value.message            # the reference id is kept
    assert time.monotonic() - t0 < 120                     # not the full 3-minute download wait
    assert [k for k, _ in person.asked] == ["captcha"]     # the CAPTCHA was still answered by a person


def test_json_fallback_ignores_the_stale_pdf_too_large_message(tmp_path):
    # Run #105: on the live portal the "Unable to generate PDF... too large" message stays in the
    # dialog while the JSON is fetched. The JSON fetch must not mistake that PDF-only error for a
    # refusal of the JSON; it downloads the JSON.
    person = Person("2CJFN")
    agent = _agent(tmp_path, person, ais_docs=("pdf",))
    try:
        _route(agent, extra_html="<script>window.AIS_PDF_TOO_LARGE = true; "
                                  "window.AIS_PDF_ERROR_STICKY = true;</script>")
        agent.login(Credentials(PAN, "s3cret-Pass"))
        saved = agent.fetch_ais()
    finally:
        agent.close()
    assert saved.kind == "ais" and saved.details["encrypted"] is True   # the JSON was saved
    assert [k for k, _ in person.asked] == ["captcha"]                  # one CAPTCHA, not refused twice
    stored = tmp_path / "media" / PAN / "FY2026-27"
    assert [p.read_text() for p in stored.glob("AIS_*.json")] == [ENCRYPTED_AIS]


def test_ais_pdf_too_large_falls_back_to_the_json(tmp_path):
    # Default AIS is the PDF (no CAPTCHA). When the portal refuses it as "too large to generate",
    # the agent fetches the JSON (AIS Utility file) for that year instead, via a person's CAPTCHA.
    person = Person("2CJFN")
    agent = _agent(tmp_path, person, ais_docs=("pdf",))
    try:
        _route(agent, extra_html="<script>window.AIS_PDF_TOO_LARGE = true;</script>")
        agent.login(Credentials(PAN, "s3cret-Pass"))
        saved = agent.fetch_ais()
    finally:
        agent.close()
    assert saved.kind == "ais" and saved.period == "FY2026-27"        # the JSON, not the PDF
    assert saved.details["encrypted"] is True
    assert [k for k, _ in person.asked] == ["captcha"]                # the JSON asked a person
    details = " ".join(s["detail"] for s in agent.steps)
    assert "too large" in details and "fetching the JSON" in details
    assert any("PDF too large" in n for n in saved.notes)
    stored = tmp_path / "media" / PAN / "FY2026-27"
    assert [p.read_text() for p in stored.glob("AIS_*.json")] == [ENCRYPTED_AIS]


def test_wrong_captcha_answer_asks_again_with_the_new_picture(tmp_path):
    person = Person("WRONG", "2CJFN")
    agent = _agent(tmp_path, person)
    try:
        _route(agent)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        saved = agent.fetch_ais()
        proceeds = agent._ais_tab.evaluate("proceeds")
    finally:
        agent.close()
    assert [k for k, _ in person.asked] == ["captcha", "captcha"]
    assert proceeds == 2
    assert saved.details["encrypted"] is True


def test_captcha_rejected_three_times_stops(tmp_path):
    agent = _agent(tmp_path, Person("A", "B", "C"))
    try:
        _route(agent)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        with pytest.raises(AgentStopped) as e:
            agent.fetch_ais()
    finally:
        agent.close()
    assert e.value.code == "captcha_rejected"


class FakeOcr:
    name = "Fake reader"

    def __init__(self, *answers):
        self.answers, self.images = list(answers), []

    def read(self, image):
        self.images.append(image)
        return self.answers.pop(0)


def _ocr_agent(tmp_path, ocr, person=None, tries=5):
    config = AgentConfig(portal_url=LOGIN_URL, headless=True, media_dir=tmp_path / "media",
                         screenshot_dir=tmp_path / "screens", stealth=False, return_docs=("json",),
                         ais_docs=("json",), captcha_mode="auto", captcha_machine_tries=tries)
    agent = TaxPortalAgent(config, ask_human=person)
    agent._captcha_reader, agent._captcha_reader_built = ocr, True
    agent.start()
    return agent


def test_ocr_reads_the_live_portal_captcha_without_a_person(tmp_path):
    ocr = FakeOcr("WRONG", "2CJFN")
    agent = _ocr_agent(tmp_path, ocr)            # no person at all
    try:
        _route(agent)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        saved = agent.fetch_ais()
        proceeds = agent._ais_tab.evaluate("proceeds")
    finally:
        agent.close()
    assert len(ocr.images) == 2 and ocr.images[0][:8] == b"\x89PNG\r\n\x1a\n"
    assert proceeds == 2
    assert saved.details["encrypted"] is True


def test_fixed_route_never_asks_claude(tmp_path):
    claude = ScriptedClaude(pick="AIS")
    agent = _agent(tmp_path, Person("2CJFN"), claude)
    try:
        _route(agent)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        agent.fetch_ais()
    finally:
        agent.close()
    assert claude.calls == [] and agent.llm_steps == 0


def test_claude_finds_a_renamed_ais_link(tmp_path):
    claude = ScriptedClaude(pick="AIS")
    agent = _agent(tmp_path, Person("2CJFN"), claude)
    try:
        _route(agent, ais_id="ais-menu-2027")         # the fixed route looks for a#AIS
        agent.login(Credentials(PAN, "s3cret-Pass"))
        saved = agent.fetch_ais()
    finally:
        agent.close()
    assert agent.llm_steps == 1
    goal, page_text, elements = claude.calls[0]
    assert "AIS" in goal
    shown = page_text + " ".join(e.text for e in elements)
    assert PAN not in shown and "Aarav" not in shown and "s3cret-Pass" not in shown
    assert any("LLM clicked 'AIS'" in s["detail"] for s in agent.steps)
    assert saved.period == "FY2026-27" and saved.details["encrypted"] is True


class ScriptedLocator(ScriptedClaude):
    """ScriptedClaude plus Tier 2 `locate`: answers with the on-screen control whose text is
    `locate_pick` (None -> unsure). Its calls are kept apart from the Tier 3 `decide` calls."""

    def __init__(self, locate_pick=None, pick=None, **kw):
        super().__init__(pick=pick, **kw)
        self.locate_pick = locate_pick
        self.locate_calls = []

    def locate(self, goal, page_text, elements):
        self.locate_calls.append((goal, page_text, elements))
        for e in elements:
            if self.locate_pick and e.text.strip().lower() == self.locate_pick.lower():
                return Decision(action="click", element=e.ref, reason=f"'{e.text}' is the control")
        return Decision(action="unsure", element=None, reason="not on screen")


def _locator_saw(nav):
    return " ".join(g + t + " ".join(e.text + " ".join(e.options) for e in els) for g, t, els in nav.locate_calls)


def test_tier2_relocate_finds_a_renamed_ais_link_in_one_call(tmp_path):
    nav = ScriptedLocator(locate_pick="AIS")
    agent = _agent(tmp_path, Person("2CJFN"), nav)
    try:
        _route(agent, ais_id="ais-menu-2027")         # the fixed route looks for a#AIS
        agent.login(Credentials(PAN, "s3cret-Pass"))
        saved = agent.fetch_ais()
    finally:
        agent.close()
    assert saved.period == "FY2026-27"
    assert agent.llm_steps == 1 and agent.llm_relocates == 1 and agent.llm_relocate_hits == 1
    assert nav.calls == []                             # Tier 3 never needed
    seen = _locator_saw(nav)
    assert PAN not in seen and "Aarav" not in seen and "s3cret-Pass" not in seen
    assert any("found the moved control in one step" in s["detail"] for s in agent.steps)


def test_tier2_unsure_falls_through_to_the_tier3_loop(tmp_path):
    # A renamed multi-level menu: the single-shot relocate can't point at one control, so the
    # step-by-step decision loop takes over and still gets there, with no PII to either tier.
    nav = ScriptedLocator(locate_pick=None,
                          pick=["e-Filing Services", "Income Tax Returns", "View Filed Returns"])
    agent = _agent(tmp_path, navigator=nav)
    try:
        _route(agent, efile="e-Filing Services")
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_filed_returns(years=1)
    finally:
        agent.close()
    assert result.years == ["2026-27"]
    assert agent.llm_relocates >= 1 and agent.llm_relocate_hits == 0 and nav.calls
    assert agent.llm_steps == agent.llm_relocates + len(nav.calls)
    seen = _locator_saw(nav) + _claude_saw(nav)
    assert PAN not in seen and "AARAV" not in seen.upper() and "SHARMA" not in seen.upper()
    assert "s3cret-Pass" not in seen


def test_tier2_never_clicks_a_blocked_control(tmp_path):
    # The relocate answer is checked like any LLM move: "Log out" is refused, and Tier 3 goes on.
    nav = ScriptedLocator(locate_pick="Log out", pick="AIS")
    agent = _agent(tmp_path, Person("2CJFN"), nav)
    try:
        agent._context.add_init_script("""document.addEventListener('DOMContentLoaded', () => {
            const b = document.createElement('button'); b.textContent = 'Log out';
            b.onclick = () => { window.loggedOut = true; }; document.body.prepend(b); });""")
        _route(agent, ais_id="ais-menu-2027")
        agent.login(Credentials(PAN, "s3cret-Pass"))
        saved = agent.fetch_ais()
        logged_out = agent.page.evaluate("window.loggedOut === true")
    finally:
        agent.close()
    assert saved.period == "FY2026-27"
    assert not logged_out
    assert agent.llm_relocates == 1 and agent.llm_relocate_hits == 0 and len(nav.calls) == 1
    assert any("blocked action 'Log out'" in s["detail"] for s in agent.steps)


def test_reordered_flow_escalates_tier2_then_tier3_and_leaks_no_pii(tmp_path):
    # Phase 6: the portal inserts a new "View my statement" step before the (also renamed) download
    # button. The fixed route finds neither. Tier 2 can't point at a control that isn't on screen
    # yet, so Tier 3 clicks through the new step; then Tier 2 finds the renamed button. Nothing
    # sent to the LLM in either tier carries the PAN, the taxpayer's name or the password.
    gate = ('<button id="gate" onclick="document.getElementById(\'open\').style.display=\'\';'
            'this.remove()">View my statement</button>'
            '<button id="open" style="display:none">Get AIS files (F.Y. 2026-27)</button>')
    nav = ScriptedLocator(locate_pick="Get AIS files (F.Y. 2026-27)",
                          pick=["View my statement", "Get AIS files (F.Y. 2026-27)"])
    person = Person("2CJFN")
    agent = _agent(tmp_path, person, nav)
    try:
        _route(agent, card_html="", extra_html=gate)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        saved = agent.fetch_ais()
    finally:
        agent.close()
    assert saved.period == "FY2026-27"
    # Fallback 1 (show the statement): Tier 2 unsure -> Tier 3 clicks the new step.
    # Fallback 2 (open the download dialog): Tier 2 points straight at the renamed button.
    assert agent.llm_relocates == 2 and agent.llm_relocate_hits == 1
    assert len(nav.calls) == 1 and agent.llm_steps == 3
    steps = [s["detail"] for s in agent.steps if s["step"] == "llm"]
    assert any("clicked 'View my statement'" in d for d in steps)
    assert any("found the moved control in one step" in d for d in steps)
    assert [k for k, _ in person.asked] == ["captcha"]                    # CAPTCHA still human-only
    seen = _locator_saw(nav) + _claude_saw(nav)
    assert PAN not in seen and "AARAV" not in seen.upper() and "SHARMA" not in seen.upper()
    assert "s3cret-Pass" not in seen
    assert agent._pii_scrubs == 0           # the normal redaction was enough; the guard had nothing to fix


def test_claude_finds_a_renamed_download_button_and_captcha_stays_human(tmp_path):
    claude = ScriptedClaude(pick="Get AIS files (F.Y. 2026-27)")
    person = Person("2CJFN")
    agent = _agent(tmp_path, person, claude)
    try:
        _route(agent, opener="Get AIS files (F.Y. 2026-27)")
        agent.login(Credentials(PAN, "s3cret-Pass"))
        saved = agent.fetch_ais()
    finally:
        agent.close()
    assert agent.llm_steps == 1
    assert [k for k, _ in person.asked] == ["captcha"]        # the CAPTCHA still went to a person
    assert all("captcha" not in (g + t).lower() for g, t, _ in claude.calls)
    assert saved.period == "FY2026-27"                         # read from the page, not the opener


# The live statement view: TIS and AIS cards, each with icon controls along the bottom. On the
# AIS card the download icon is NOT a <button> (a bare clickable element), and a share/upload
# <button> and an info bulb sit next to it. Here the upload button is placed rightmost, so the
# agent's first pick does nothing and it must move on to the real download icon.
def _statement_view(ais_title="Annual Information Statement (AIS - Form 168)", download_tag="span",
                    top='<button class="dropdownMenuButton">F.Y. 2026-27</button>'):
    icon = 'style="display:inline-block;width:30px;height:30px;cursor:pointer"'
    return f"""{top}
<div class="cards">
  <div class="card"><div>Taxpayer Information Summary (TIS)</div>
    <div class="bar"><button {icon} onclick="window.clicked='tis'"><svg width="20" height="20"></svg></button></div></div>
  <div class="card"><div role="button">{ais_title}
      <img src="bulb.png" width="12" height="12" onclick="window.clicked='bulb'"></div>
    <div class="bar"><{download_tag} id="open" {icon}><svg width="20" height="20"></svg></{download_tag}>
      <button {icon} onclick="window.clicked='share'"><svg width="20" height="20"></svg></button></div></div>
</div>"""


def test_statement_view_tries_the_ais_card_icons_until_one_opens_the_download(tmp_path):
    person = Person("2CJFN")
    agent = _agent(tmp_path, person)
    try:
        _route(agent, card_html=_statement_view())
        agent.login(Credentials(PAN, "s3cret-Pass"))
        saved = agent.fetch_ais()
    finally:
        agent.close()
    clicks = [s["detail"].strip() for s in agent.steps if s["detail"].strip().startswith("clicking <")]
    assert agent.llm_steps == 0                                   # no LLM needed
    # The share <button> (rightmost) was tried first and did nothing; the <span> icon worked.
    assert [c.split(">")[0] for c in clicks] == ["clicking <button", "clicking <span"], clicks
    assert any("it opened the download dialog" in s["detail"] for s in agent.steps)
    assert [k for k, _ in person.asked] == ["captcha"]
    assert saved.period == "FY2026-27"


def _year_dropdown(years, leftover="backdrop"):
    """The live statement view's year picker: a "F.Y. 2026-27" toggle opening a menu of years.
    Like the live portal, a download leaves something over the page that swallows clicks:
    leftover="backdrop": a bare backdrop with no close control (only a new AIS tab gets past it);
    leftover="dialog": the download dialog with its own x button."""
    items = "".join(f'<li class="dropdown-item" onclick="pickYear(\'{y}\')">F.Y. {y}</li>' for y in years)
    return f"""<div class="dropdown">
  <button id="fybtn" class="dropdownMenuButton dropdown-toggle" aria-haspopup="true"
          onclick="document.getElementById('fymenu').style.display='block'">F.Y. {years[0]}</button>
  <ul id="fymenu" class="dropdown-menu" style="display:none">{items}</ul></div>
<script>
function pickYear(y) {{
  document.getElementById('fybtn').innerText = 'F.Y. ' + y;
  document.getElementById('fymenu').style.display = 'none';
  fyTag = btoa(y);
}}
document.addEventListener('keydown', (e) => {{
  if (e.key === 'Escape') document.getElementById('fymenu').style.display = 'none';
}});
document.addEventListener('click', (e) => {{
  if (e.target && e.target.id === 'proceed') setTimeout(() => {{
    const b = document.createElement('div');
    b.style.cssText = 'position:fixed;inset:0;z-index:9999;background:rgba(0,0,0,.3)';
    if ('{leftover}' === 'dialog') {{
      b.className = 'modal show';
      b.setAttribute('role', 'dialog');
      b.innerHTML = '<div class="modal-content" style="background:#fff;width:300px;margin:100px auto;padding:20px">'
        + 'Download AIS related documents <button class="close">×</button></div>';
      document.body.appendChild(b);
      b.querySelector('.close').onclick = () => b.remove();
    }} else {{
      b.className = 'modal-backdrop';
      document.body.appendChild(b);
    }}
  }}, 300);
}});
</script>"""


def test_statement_view_all_years_reopens_ais_when_a_popup_blocks_the_year_dropdown(tmp_path):
    person = Person("2CJFN", "2CJFN")
    agent = _agent(tmp_path, person)
    try:
        _route(agent, card_html=_statement_view(top=_year_dropdown(["2026-27", "2025-26"])))
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_ais_all()
    finally:
        agent.close()
    details = [s["detail"] for s in agent.steps]
    assert result.years == ["2026-27", "2025-26"] and result.failed == [], (result, details[-25:])
    assert len(person.asked) == 2                                  # one CAPTCHA per year
    assert agent.llm_steps == 0
    assert any("the year dropdown is covered by <div.modal-backdrop>" in d for d in details), details[-25:]
    assert any("opening AIS again from the e-Filing menu" in d for d in details)
    for fy in result.years:
        assert len(list((tmp_path / "media" / PAN / f"FY{fy}").glob("AIS_*.json"))) == 1


def test_statement_view_all_years_closes_the_leftover_download_dialog(tmp_path):
    person = Person("2CJFN", "2CJFN")
    agent = _agent(tmp_path, person)
    try:
        _route(agent, card_html=_statement_view(top=_year_dropdown(["2026-27", "2025-26"], leftover="dialog")))
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_ais_all()
    finally:
        agent.close()
    details = [s["detail"] for s in agent.steps]
    assert result.years == ["2026-27", "2025-26"] and result.failed == [], (result, details[-25:])
    assert agent.llm_steps == 0
    # Escape or the popup's own x cleared it; no need to open AIS again.
    assert not any("opening AIS again" in d for d in details), details[-25:]


def test_ais_json_and_pdf_both_saved_from_the_same_dialog(tmp_path):
    person = Person("2CJFN")
    agent = _agent(tmp_path, person, ais_docs=("json", "pdf"))
    try:
        _route(agent, years=["2026-27"])
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_ais_all()
    finally:
        agent.close()
    assert result.years == ["2026-27"] and result.failed == [], result.failed
    assert [f.kind for f in result.files] == ["ais", "ais_pdf"]
    folder = tmp_path / "media" / PAN / "FY2026-27"
    assert len(list(folder.glob("AIS_*.json"))) == 1 and len(list(folder.glob("AIS_*.pdf"))) == 1
    assert [k for k, _ in person.asked] == ["captcha"]                 # only the JSON asks for a CAPTCHA
    assert any("the download dialog is still open" in s["detail"] for s in agent.steps)   # PDF: no reopening


def test_ais_pdf_that_fails_its_check_keeps_the_json(tmp_path):
    agent = _agent(tmp_path, Person("2CJFN"), ais_docs=("json", "pdf"))
    try:
        _route(agent, years=["2026-27"], extra_html="<script>window.AIS_PDF_BROKEN = true</script>")
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_ais_all()
    finally:
        agent.close()
    assert result.years == ["2026-27"]
    assert [f.kind for f in result.files] == ["ais"]                   # the JSON is kept
    assert result.failed == ["FY 2026-27 PDF: file_check_failed"]


def _format_menu_view(icon_works=True):
    """The live statement view as seen in run #117 (FY 2024-25): the AIS card's download icon
    opens a small menu of formats; clicking a format's label does nothing, the download icon
    beside it starts the file. icon_works=False: nothing in the menu starts a download."""
    icon = 'style="display:inline-block;width:30px;height:30px;cursor:pointer"'
    pdf = "opened = true; document.getElementById('dp').click()" if icon_works else ""
    pic = 'src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==" width="20" height="20"'
    return f"""<button class="dropdownMenuButton">F.Y. 2026-27</button>
<span id="open" style="display:none"></span>
<div class="cards">
  <div class="card"><div>Taxpayer Information Summary (TIS)</div>
    <div class="bar"><button {icon} onclick="window.clicked='tis'"><svg width="20" height="20"></svg></button></div></div>
  <div class="card"><div role="button">Annual Information Statement (AIS)</div>
    <div class="bar"><span {icon} onclick="document.getElementById('fmtmenu').style.display='block'"><svg width="20" height="20"></svg></span></div>
    <ul id="fmtmenu" style="display:none">
      <li><span>Annual Information Statement (AIS) - PDF</span> <img class="dl-icon" title="Download" {pic} onclick="{pdf}"></li>
      <li><span>Annual Information Statement (AIS) - JSON</span> <img class="dl-icon" title="Download" {pic}></li>
    </ul></div>
</div>"""


def test_format_menu_presses_the_download_icon_beside_the_chosen_format(tmp_path):
    agent = _agent(tmp_path, ais_docs=("pdf",))
    try:
        _route(agent, card_html=_format_menu_view())
        agent.login(Credentials(PAN, "s3cret-Pass"))
        t0 = time.time()
        saved = agent.fetch_ais()
        took = time.time() - t0
    finally:
        agent.close()
    details = [s["detail"] for s in agent.steps]
    assert any("opened a menu of file formats" in d for d in details)
    assert any("pressing the control beside the PDF option" in d for d in details)
    assert saved.period == "FY2026-27" and str(saved.path).endswith(".pdf")
    assert took < 60, took                       # was a 3-minute wait in run #117


def test_format_menu_that_starts_nothing_retries_in_a_fresh_ais_tab(tmp_path):
    # Run #117 -> #118: the same year showed a dead format menu once and the normal dialog the
    # next time. The agent opens AIS again and gets the file on the second try.
    agent = _agent(tmp_path, ais_docs=("pdf",))
    try:
        _route(agent, card_html=_format_menu_view(icon_works=False), later_ais_normal=True)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        t0 = time.time()
        saved = agent.fetch_ais()
        took = time.time() - t0
    finally:
        agent.close()
    details = [s["detail"] for s in agent.steps]
    assert any("opening AIS again and trying this year once more" in d for d in details)
    assert saved.period == "FY2026-27" and str(saved.path).endswith(".pdf")
    assert took < 90, took                       # one fast give-up + a normal fetch, not 3 minutes


def test_format_menu_that_never_works_loses_only_that_year(tmp_path):
    agent = _agent(tmp_path, ais_docs=("pdf",))
    try:
        _route(agent, card_html=_format_menu_view(icon_works=False))     # every AIS load is broken
        agent.login(Credentials(PAN, "s3cret-Pass"))
        t0 = time.time()
        with pytest.raises(AgentStopped) as e:
            agent.fetch_ais()
        took = time.time() - t0
    finally:
        agent.close()
    assert e.value.code == "download_missing"    # a year-only stop: fetch_ais_all goes on to the next year
    assert "Tried twice" in e.value.message and "format menu" in e.value.message
    assert took < 120, took                      # two fast give-ups, not two 3-minute waits


def test_statement_view_older_year_card_without_form_number(tmp_path):
    person = Person("2CJFN")
    agent = _agent(tmp_path, person)
    try:
        _route(agent, card_html=_statement_view("Annual Information Statement (AIS)", download_tag="a"))
        agent.login(Credentials(PAN, "s3cret-Pass"))
        saved = agent.fetch_ais()
    finally:
        agent.close()
    assert agent.llm_steps == 0
    assert saved.period == "FY2026-27"


def test_when_claude_cannot_help_the_fixed_error_stops_the_run(tmp_path):
    agent = _agent(tmp_path, Person("2CJFN"), ScriptedClaude(pick=None))
    try:
        _route(agent, ais_id="ais-menu-2027")
        agent.login(Credentials(PAN, "s3cret-Pass"))
        with pytest.raises(AgentStopped) as e:
            agent.fetch_ais()
    finally:
        agent.close()
    assert e.value.code == "element_missing"
    assert any(s["step"] == "llm" and s["status"] == "stopped" for s in agent.steps)


def test_fetch_ais_all_years_one_captcha_each(tmp_path):
    person = Person("2CJFN", "2CJFN", "2CJFN")
    agent = _agent(tmp_path, person)
    saved_as_we_go = []
    try:
        _route(agent, years=["2026-27", "2025-26", "2024-25"])
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_ais_all(on_saved=saved_as_we_go.append)
    finally:
        agent.close()
    assert result.years == ["2026-27", "2025-26", "2024-25"] and result.failed == []
    assert saved_as_we_go == result.files
    assert len(person.asked) == 3
    for fy in result.years:
        assert len(list((tmp_path / "media" / PAN / f"FY{fy}").glob("AIS_*.json"))) == 1


def test_fetch_ais_all_takes_the_newest_three_years_as_pdf_without_a_captcha(tmp_path):
    person = Person()                                   # must never be asked
    agent = _agent(tmp_path, person, ais_docs=AgentConfig().ais_docs)   # the default: PDF only
    try:
        _route(agent, years=["2026-27", "2025-26", "2024-25", "2023-24"])
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_ais_all()
    finally:
        agent.close()
    assert AgentConfig().ais_docs == ("pdf",) and AgentConfig().ais_years == 3
    assert result.years == ["2026-27", "2025-26", "2024-25"] and result.failed == []
    assert [f.kind for f in result.files] == ["ais_pdf"] * 3
    assert person.asked == []                           # the PDF asks for no CAPTCHA
    assert not (tmp_path / "media" / PAN / "FY2023-24").exists()


def test_fetch_ais_all_years_when_set_to_zero(tmp_path):
    agent = _agent(tmp_path, Person("2CJFN", "2CJFN", "2CJFN", "2CJFN"), ais_years=0)
    try:
        _route(agent, years=["2026-27", "2025-26", "2024-25", "2023-24"])
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_ais_all()
    finally:
        agent.close()
    assert result.years == ["2026-27", "2025-26", "2024-25", "2023-24"]


def test_download_and_years_only_on_the_ais_tab_next_to_instructions(tmp_path):
    person = Person("2CJFN", "2CJFN")
    agent = _agent(tmp_path, person)
    try:
        _route(agent, years=["2025-26", "2024-25"], tabs=True)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_ais_all()
    finally:
        agent.close()
    assert result.years == ["2025-26", "2024-25"] and result.failed == []
    assert any("tab next to Instructions" in s["detail"] for s in agent.steps), [s["detail"] for s in agent.steps if s["step"] == "select_fy"]


def test_slow_statement_view_is_waited_for_not_left_through_the_top_menu(tmp_path):
    # Live portal (run #95): the AIS tab's year selector took longer than one check, the agent
    # moved on to the top-menu 'AIS' link, which goes back to Instructions, and found no year.
    agent = _agent(tmp_path, Person(), ais_docs=("pdf",))
    try:
        _route(agent, years=["2025-26", "2024-25"], tabs=True, pane_delay_ms=4000, top_ais_resets=True)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_ais_all()
    finally:
        agent.close()
    details = [s["detail"] for s in agent.steps if s["step"] == "select_fy"]
    assert result.years == ["2025-26", "2024-25"] and result.failed == [], details
    assert not any("(nav)" in d for d in details), details     # never left through the top menu


def test_ais_pdf_too_large_is_reported_at_once_not_after_three_minutes(tmp_path):
    # Fallback off here, to test the fast detection on its own (the fallback has its own test).
    agent = _agent(tmp_path, Person(), ais_docs=("pdf",), ais_json_if_pdf_too_large=False)
    t0 = time.monotonic()
    try:
        _route(agent, years=["2025-26", "2024-25"], extra_html="<script>window.AIS_PDF_TOO_LARGE = true;</script>")
        agent.login(Credentials(PAN, "s3cret-Pass"))
        with pytest.raises(AgentStopped) as e:          # every year refused: nothing saved, the run stops
            agent.fetch_ais_all()
    finally:
        agent.close()
    assert e.value.code == "ais_pdf_too_large" and "AIS Utility" in e.value.message
    assert time.monotonic() - t0 < 90                    # not 2 x 3-minute waits
    assert any("the portal says: Unable to generate PDF as data is too large" in s["detail"] for s in agent.steps)


def test_claude_finds_the_year_tab_when_its_label_changed(tmp_path):
    claude = ScriptedClaude(pick="Statement view")
    agent = _agent(tmp_path, Person("2CJFN", "2CJFN"), claude)
    try:
        _route(agent, years=["2025-26", "2024-25"], tabs=True, tab_label="Statement view")
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_ais_all()
    finally:
        agent.close()
    assert result.years == ["2025-26", "2024-25"] and result.failed == []
    assert agent.llm_steps == 1 and "financial year" in claude.calls[0][0]


def test_fetch_ais_all_without_a_year_selector_saves_the_shown_year_and_says_so(tmp_path):
    agent = _agent(tmp_path, Person("2CJFN"))
    try:
        _route(agent)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_ais_all()
    finally:
        agent.close()
    assert result.years == ["2026-27"]
    assert result.failed and "year selector" in result.failed[0]
    assert any("text that looks like a year" in s["detail"] for s in agent.steps)


def test_filed_returns_default_is_the_configured_newest_years(tmp_path):
    assert AgentConfig().return_years == 3
    agent = _agent(tmp_path, return_years=2)
    try:
        _route(agent)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_filed_returns()            # no count given: config.return_years
    finally:
        agent.close()
    assert result.years == ["2026-27", "2025-26"]
    assert not (tmp_path / "media" / PAN / "AY2024-25").exists()


def test_filed_returns_waits_for_cards_that_load_after_the_heading(tmp_path):
    agent = _agent(tmp_path)
    try:
        _route(agent, cards_delay_ms=2000)      # live portal: heading first, cards a moment later
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_filed_returns(years=1)
    finally:
        agent.close()
    assert result.years == ["2026-27"] and [f.kind for f in result.files] == ["itr_json", "itr_form_json"]


def test_filed_returns_list_that_never_loads_stops_instead_of_reporting_zero(tmp_path):
    agent = _agent(tmp_path)
    try:
        _route(agent, cards_delay_ms=-1)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        with pytest.raises(AgentStopped) as e:
            agent.fetch_filed_returns()
    finally:
        agent.close()
    assert e.value.code == "returns_list_missing"


def test_filed_returns_fixed_route_fetches_every_return(tmp_path):
    claude = ScriptedClaude(pick="e-File")
    agent = _agent(tmp_path, navigator=claude)
    try:
        _route(agent)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_filed_returns()
    finally:
        agent.close()
    assert claude.calls == []                                        # the fixed route matched
    assert result.years == ["2026-27", "2025-26", "2024-25"]          # View More pressed for the older one
    assert [(c["assessment_year"], c["itr_form"], c["ack_no"], c["filing_date"]) for c in result.returns][:1] == \
        [("2026-27", "ITR-2", "414818620120726", "2026-07-12")]
    # Only the JSON (set in _agent), each with the ITR PDF built from it: 2026-27 and 2025-26;
    # 2024-25 offers no JSON, which is noted, not a failure.
    assert [f.kind for f in result.files] == ["itr_json", "itr_form_json"] * 2 and result.failed == []
    assert any(s["status"] == "skipped" and "2024-25" in s["detail"] for s in agent.steps)
    ay = tmp_path / "media" / PAN / "AY2026-27"
    assert sorted(p.name for p in ay.iterdir()) == ["ITR_ITR-2_414818620120726.json",
                                                     "ITR_ITR-2_414818620120726_from-json.pdf"]


def test_filed_returns_all_three_documents_when_configured(tmp_path):
    agent = _agent(tmp_path)
    agent.config.return_docs = ("form", "receipt", "json")
    agent.config.return_form_from_json = False          # the portal's own ITR PDF instead
    try:
        _route(agent)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_filed_returns(years=1)
    finally:
        agent.close()
    ay = tmp_path / "media" / PAN / "AY2026-27"
    assert sorted(p.name for p in ay.iterdir()) == [
        "ITR-V_414818620120726.pdf", "ITR_ITR-2_414818620120726.json", "ITR_ITR-2_414818620120726.pdf"]
    assert len(result.files) == 3


def test_claude_finds_a_renamed_efile_menu_and_never_sees_pan_or_name(tmp_path):
    claude = ScriptedClaude(pick=["e-Filing Services", "Income Tax Returns", "View Filed Returns"],
                            say_done_first=True)
    agent = _agent(tmp_path, navigator=claude)
    try:
        _route(agent, efile="e-Filing Services")
        agent.login(Credentials(PAN, "s3cret-Pass"))
        result = agent.fetch_filed_returns(years=1)
    finally:
        agent.close()
    assert result.years == ["2026-27"] and [f.kind for f in result.files] == ["itr_json", "itr_form_json"]
    assert agent.llm_steps >= 3
    assert any("NOT reached" in s["detail"] or "goal is reached" in s["detail"] for s in agent.steps)
    seen = _claude_saw(claude)
    assert PAN not in seen and "AARAV" not in seen.upper() and "SHARMA" not in seen.upper()
    assert "s3cret-Pass" not in seen and "[NAME]" in seen


def test_home_page_url_is_normalised_to_the_login_route(tmp_path):
    # A customer saved with the public home page (no PAN box) must still log in: the agent
    # always enters income-tax.gov.in at its canonical login SPA route.
    person = Person("2CJFN")
    config = AgentConfig(portal_url="https://www.incometax.gov.in/iec/foportal", headless=True,
                         media_dir=tmp_path / "media", screenshot_dir=tmp_path / "screens", stealth=False)
    agent = TaxPortalAgent(config, ask_human=person)
    agent.start()
    try:
        _route(agent)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        assert agent.page.url.endswith("#/dashboard")
        assert agent.portal_name == "AARAV SHARMA"
    finally:
        agent.close()


def test_wrong_password_stops_without_retry(tmp_path):
    agent = _agent(tmp_path)
    try:
        _route(agent, wrong_password=True)
        with pytest.raises(AgentStopped) as e:
            agent.login(Credentials(PAN, "wrong"))
        submits = agent.page.evaluate("submits")
    finally:
        agent.close()
    assert e.value.code == "wrong_password"
    assert submits == 1          # a wrong password is never sent twice


def test_asking_for_a_year_the_page_cannot_show_stops(tmp_path):
    agent = _agent(tmp_path)
    try:
        _route(agent)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        with pytest.raises(AgentStopped) as e:
            agent.fetch_ais("2023-24")
    finally:
        agent.close()
    assert e.value.code == "fy_not_available"


def test_check_ais_download(tmp_path):
    enc = tmp_path / "enc.json"
    enc.write_text(ENCRYPTED_AIS)
    assert check_ais_download(enc, PAN, "2026-27") == {"encrypted": True, "financial_year": "2026-27"}

    plain = tmp_path / "plain.json"
    plain.write_text('{"pan": "%s", "financial_year": "2026-27"}' % PAN)
    assert check_ais_download(plain, PAN, "2026-27")["pan"] == PAN

    html = tmp_path / "error.json"
    html.write_text("<html><body>Session expired</body></html>" * 20)
    with pytest.raises(CheckFailed):
        check_ais_download(html, PAN, "2026-27")


def test_fy_key():
    assert fy_key("Download AIS/TIS (F.Y. 2026-27)") == "2026-27"
    assert fy_key("2025-2026") == "2025-26"
    assert fy_key("no year here") is None


def test_ais_access_fails_fast_never_clicks_ok_and_logs_the_handover_calls(tmp_path):
    # Live portal (runs #113-#128): AIS stays on /portal/access and says "network issue", with
    # an "Ok" that closes the tab. The agent must not press it and must not wait it out: it
    # stops AIS at once, records the handover's network calls, and a later try works.
    agent = _agent(tmp_path, Person("2CJFN"))
    try:
        _route(agent, ais_access_stuck=1)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        t0 = time.monotonic()
        with pytest.raises(AgentStopped) as stop:
            agent.fetch_ais()
        took = time.monotonic() - t0
        assert stop.value.code == "ais_access"
        assert not [p for p in agent._context.pages if "ais.insight" in p.url]   # stuck tab closed
        saved = agent.fetch_ais()                     # the later try (the worker's retry)
    finally:
        agent.close()
    details = " ".join(s["detail"] for s in agent.steps)
    assert took < 12, took                            # was 20 s + 30 s + 20 s
    assert 'clicking "Ok"' not in details
    assert "AIS refused the handover" in details and "network issue" in details
    assert "/portal/api/handover -> 503" in details and "Service Unavailable" in details
    assert "eyJhbGciOiJIUzI1NiJ9" not in details      # token-like strings are masked
    assert saved.period == "FY2026-27"


def test_ais_access_page_with_no_message_gives_up_after_the_wait(tmp_path, monkeypatch):
    from payroll.features.tax_fetch import real_portal
    monkeypatch.setattr(real_portal, "AIS_ACCESS_WAIT_MS", 1500)
    agent = _agent(tmp_path, Person("2CJFN"))
    try:
        _route(agent, ais_access_stuck=1, access_silent=True)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        with pytest.raises(AgentStopped) as stop:
            agent.fetch_ais()
    finally:
        agent.close()
    assert stop.value.code == "ais_access" and "stayed on its access page" in stop.value.message


class _StubAgent:
    def __init__(self):
        self.records = []

    def _record(self, step, status, detail):
        self.records.append(detail)


def test_combined_run_retries_ais_after_the_filed_returns():
    from payroll.features.tax_fetch.worker import RunExecutor
    order, ais_tries = [], []

    def do_ais():
        ais_tries.append(1)
        order.append("ais")
        if len(ais_tries) == 1:
            raise AgentStopped("ais_access", "AIS refused the handover")
        return {"years": ["2026-27"], "files": 1, "new": 1, "unchanged": 0, "failed": []}

    def do_returns():
        order.append("returns")
        return {"years": ["2026-27"], "files": 3, "new": 3, "unchanged": 0}

    ex, agent = RunExecutor(navigator_factory=lambda: None), _StubAgent()
    try:
        summary = ex._fetch_both(None, agent, do_ais, do_returns)
    finally:
        ex.shutdown()
    assert order == ["ais", "returns", "ais"]
    assert summary["failed"] == [] and summary["files"] == 4 and summary["ais"]["years"] == ["2026-27"]
    assert any("trying AIS again" in r for r in agent.records)


def test_combined_run_retries_ais_only_once_and_not_for_other_errors():
    from payroll.features.tax_fetch.worker import RunExecutor
    calls = []

    def failing(code):
        def do_ais():
            calls.append(code)
            raise AgentStopped(code, "no")
        return do_ais

    returns = lambda: {"years": [], "files": 0, "new": 0, "unchanged": 0}
    ex = RunExecutor(navigator_factory=lambda: None)
    try:
        s1 = ex._fetch_both(None, _StubAgent(), failing("ais_access"), returns)
        s2 = ex._fetch_both(None, _StubAgent(), failing("download_missing"), returns)
    finally:
        ex.shutdown()
    assert calls == ["ais_access", "ais_access", "download_missing"]
    assert s1["failed"] == ["AIS: ais_access"] and s1["ais"]["retried"] is True
    assert s2["failed"] == ["AIS: download_missing"]


class _Saved:
    def __init__(self, doc):
        self.doc, self.notes, self.companions = doc, [], []


@pytest.mark.parametrize("code, why", [("download_missing", "download did not start"),
                                       ("file_check_failed", "file failed its check"),
                                       ("timeout", "timed out"),
                                       ("ais_pdf_too_large", "too large"),
                                       ("ais_format_menu", "did not start from the format menu")])
def test_ais_pdf_not_fetched_falls_back_to_the_json(tmp_path, code, why):
    agent = TaxPortalAgent(AgentConfig(portal_url=LOGIN_URL, media_dir=tmp_path, ais_docs=("pdf",)))
    tried = []

    def fetch_doc(doc, started):
        tried.append(doc)
        if doc == "pdf":
            raise AgentStopped(code, "no PDF")
        return _Saved(doc)

    main = agent._fetch_ais_docs(fetch_doc, "2026-27", time.monotonic())
    assert tried == ["pdf", "json"] and main.doc == "json"
    assert main.notes == [f"FY 2026-27: AIS PDF {why}; fetched the JSON (AIS Utility file) instead"]
    assert any(f"({why}); fetching the JSON" in s["detail"] for s in agent.steps)


def test_ais_pdf_fallback_skips_stops_the_json_cannot_fix(tmp_path):
    # A CAPTCHA rejection or a queued AIS is not a PDF problem: the JSON would fail the same way.
    agent = TaxPortalAgent(AgentConfig(portal_url=LOGIN_URL, media_dir=tmp_path, ais_docs=("pdf",)))
    for code in ("captcha_rejected", "ais_queued"):
        def fetch_doc(doc, started, code=code):
            raise AgentStopped(code, "no")
        with pytest.raises(AgentStopped) as stop:
            agent._fetch_ais_docs(fetch_doc, "2026-27", time.monotonic())
        assert stop.value.code == code


def test_live_captcha_not_solved_in_its_tries_gives_up_the_year_not_the_run(tmp_path):
    # ddddocr's 3 wrong answers lose only this AIS download; nobody is asked.
    from payroll.features.tax_fetch.agent import YEAR_ONLY_STOPS
    ocr, person = FakeOcr("A1", "B2", "C3"), Person("2CJFN")
    agent = _ocr_agent(tmp_path, ocr, person, tries=3)
    try:
        _route(agent)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        with pytest.raises(AgentStopped) as stop:
            agent.fetch_ais()
    finally:
        agent.close()
    assert len(ocr.images) == 3 and person.asked == []          # nobody in 'Needs you'
    assert stop.value.code == "captcha_rejected" and stop.value.code in YEAR_ONLY_STOPS


def test_live_captcha_unreadable_gives_up_without_a_person(tmp_path):
    ocr, person = FakeOcr(""), Person("2CJFN")                  # the reader makes nothing out
    agent = _ocr_agent(tmp_path, ocr, person, tries=3)
    try:
        _route(agent)
        agent.login(Credentials(PAN, "s3cret-Pass"))
        with pytest.raises(AgentStopped) as stop:
            agent.fetch_ais()
    finally:
        agent.close()
    assert person.asked == [] and stop.value.code == "captcha_rejected"
    assert "could not make out the CAPTCHA" in stop.value.message
