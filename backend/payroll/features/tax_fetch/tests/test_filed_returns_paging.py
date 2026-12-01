"""Filed-returns paging on the live portal, and skipping documents that are already saved.

The pager page below copies the live View Filed Returns footer (seen in a run screenshot):
"Items per page 06 · 1 - 6 of 17 Items   |<  <  1 of 3 pages  >  >|", where the arrows are
unlabelled icons, and each card has its own "View More" that only expands a status timeline.
"""

import json
from types import SimpleNamespace

import pytest
from playwright.sync_api import sync_playwright

from payroll.features.tax_fetch import storage
from payroll.features.tax_fetch.agent import TaxPortalAgent
from payroll.features.tax_fetch.real_portal import next_returns_page, read_return_cards, show_all_filings

PAGER_HTML = """<!doctype html><html><body><div id="list"></div>
<div class="pager" style="display:flex;align-items:center;gap:16px;font:14px sans-serif">
  <span>Items per page:</span><span>06</span><span id="items"></span>
  <span style="margin-left:300px" class="nav %(first_cls)s" id="first"><i class="icon">|&lt;</i></span>
  <span class="nav" id="prev"><i class="icon">&lt;</i></span>
  <span id="label"></span>
  <span class="nav" id="next"><i class="icon">&gt;</i></span>
  <span class="nav" id="last"><i class="icon">&gt;|</i></span>
</div>
<script>
const TOTAL = %(total)d, PER = 6, PAGES = Math.ceil(TOTAL / PER);
let current = 1; window.clicks = [];
function render() {
  const from = (current - 1) * PER;
  let html = '';
  for (let i = from; i < Math.min(from + PER, TOTAL); i++) {
    const ay = (2026 - i) + '-' + String(27 - i).padStart(2, '0');
    html += '<div class="card"><h4>A.Y. ' + ay + '</h4><p>ITR : ITR-2</p>'
          + '<p>Acknowledgement No : ' + (100000000 + i) + '</p>'
          + '<button>Download Form</button><button>Download Receipt</button><button>Download JSON</button>'
          + '<button class="vm">View More</button></div>';
  }
  document.getElementById('list').innerHTML = html;
  document.getElementById('items').innerText = (from + 1) + ' - ' + Math.min(from + PER, TOTAL) + ' of ' + TOTAL + ' Items';
  document.getElementById('label').innerText = current + ' of ' + PAGES + ' pages';
  document.getElementById('next').className = 'nav' + (current >= PAGES ? ' disabled' : '');
}
document.getElementById('next').onclick = () => { window.clicks.push('next'); if (current < PAGES) { current++; render(); } };
document.getElementById('last').onclick = () => { window.clicks.push('last'); current = PAGES; render(); };
document.getElementById('prev').onclick = () => { window.clicks.push('prev'); };
document.getElementById('first').onclick = () => { window.clicks.push('first'); };
render();
</script></body></html>"""


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        yield b
        b.close()


@pytest.fixture
def page(browser):
    p = browser.new_page(viewport={"width": 1400, "height": 900})
    yield p
    p.close()


def _load(page, total=17):
    page.set_content(PAGER_HTML % {"total": total, "first_cls": ""})


def _no_llm(*_a, **_k):
    raise AssertionError("the LLM must not be asked when the arrow can be found")


def test_unlabelled_next_arrow_walks_every_page(page):
    _load(page, total=17)
    acks = {c["ack_no"] for c in read_return_cards(page)}
    pages_seen = 1
    while next_returns_page(page, log=lambda m: None, assist=_no_llm):
        pages_seen += 1
        acks |= {c["ack_no"] for c in read_return_cards(page)}
    assert pages_seen == 3
    assert len(acks) == 17                                   # all 17 filings, not just page 1
    assert page.evaluate("window.clicks") == ["next", "next"]  # never ">|", "<" or "|<"


def test_single_page_never_clicks(page):
    _load(page, total=5)
    assert next_returns_page(page, log=lambda m: None, assist=_no_llm) is False
    assert page.evaluate("window.clicks") == []


def test_card_view_more_is_not_pressed_as_load_more(page):
    _load(page, total=17)
    page.evaluate("document.querySelectorAll('.vm').forEach(b => b.onclick = () => window.clicks.push('vm'))")
    assert show_all_filings(page, log=lambda m: None) == 6
    assert page.evaluate("window.clicks") == []


# ------------------------------------------------------------------ skip already-saved

def _fake_agent(tmp_path, skip=True):
    agent = TaxPortalAgent.__new__(TaxPortalAgent)
    agent.config = SimpleNamespace(media_dir=tmp_path, skip_saved_returns=skip)
    agent.recorded = []
    agent._record = lambda step, status, detail: agent.recorded.append((step, status, detail))
    return agent


CARD = {"assessment_year": "2024-25", "ack_no": "581822040040724", "itr_form": "ITR-2"}
PAN = "ABCDE1234F"


def _put(tmp_path, doc, data):
    path = storage.return_path(tmp_path, PAN, CARD["assessment_year"], doc, CARD["itr_form"], CARD["ack_no"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_saved_documents_are_reused_not_downloaded(tmp_path):
    agent = _fake_agent(tmp_path)
    pdf = _put(tmp_path, "form", b"%PDF-1.7\n...")
    js = _put(tmp_path, "json", json.dumps({"pan": PAN}).encode())
    for doc, path in (("form", pdf), ("json", js)):
        saved = agent._already_saved(CARD, doc, PAN)
        assert saved and saved.unchanged and saved.path == str(path)
        assert saved.sha256 == storage.sha256_of(path) and saved.details["ack_no"] == CARD["ack_no"]
    assert agent._already_saved(CARD, "receipt", PAN) is None   # not saved yet -> download it


def test_broken_saved_files_are_downloaded_again(tmp_path):
    agent = _fake_agent(tmp_path)
    _put(tmp_path, "form", b"\xac\xed\x00\x05ur\x00\x02[B%PDF-1.7")  # Java-serialised wrapper
    _put(tmp_path, "json", b"{not json")
    assert agent._already_saved(CARD, "form", PAN) is None
    assert agent._already_saved(CARD, "json", PAN) is None


def test_skip_can_be_switched_off(tmp_path):
    agent = _fake_agent(tmp_path, skip=False)
    _put(tmp_path, "form", b"%PDF-1.7\n...")
    assert agent._already_saved(CARD, "form", PAN) is None


# ------------------------------------------------------- the portal's Java-wrapped PDFs

PDF = b"%PDF-1.7\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
WRAPPED = b"\xac\xed\x00\x05sr\x00\x10some.java.Class" + b"\x00" * 200 + PDF + b"\nxp"


def test_wrapped_pdf_is_unwrapped_to_the_plain_pdf(tmp_path):
    p = tmp_path / "ITR-V_1.pdf"
    p.write_bytes(WRAPPED)
    assert storage.unwrap_java_pdf(p) is True
    assert p.read_bytes() == PDF + b"\n"
    assert storage.looks_complete(p, "receipt")
    assert storage.unwrap_java_pdf(p) is False          # a plain PDF is left alone


def test_wrapper_without_a_complete_pdf_is_left_alone(tmp_path):
    p = tmp_path / "x.pdf"
    p.write_bytes(b"\xac\xed\x00\x05 no pdf in here")
    assert storage.unwrap_java_pdf(p) is False and p.read_bytes().startswith(b"\xac\xed")


@pytest.mark.django_db
def test_repair_command_unwraps_and_drops_duplicate_copies(tmp_path, settings):
    from io import StringIO
    from django.core.management import call_command

    settings.TAX_FETCH = {**settings.TAX_FETCH, "MEDIA_DIR": tmp_path}
    ay = tmp_path / "portals" / "site" / PAN / "AY2024-25"
    ay.mkdir(parents=True)
    (ay / "ITR-V_1.pdf").write_bytes(WRAPPED)
    (ay / "ITR-V_1_v2.pdf").write_bytes(WRAPPED + b" ")
    (ay / "ITR_ITR-2_1.json").write_text("{}")
    (ay / "ITR_ITR-2_1_v2.json").write_text("{ }")               # JSON versions are kept

    call_command("repair_return_pdfs", stdout=StringIO())         # dry run: nothing changes
    assert (ay / "ITR-V_1_v2.pdf").exists() and (ay / "ITR-V_1.pdf").read_bytes() == WRAPPED

    call_command("repair_return_pdfs", "--apply", stdout=StringIO())
    assert sorted(p.name for p in ay.iterdir()) == ["ITR-V_1.pdf", "ITR_ITR-2_1.json", "ITR_ITR-2_1_v2.json"]
    assert (ay / "ITR-V_1.pdf").read_bytes() == PDF + b"\n"


# ------------------------------------------------------------ the name from the filed ITR

def _itr(tmp_path, pan, form="ITR2", names=("RAVI", "KUMAR", "SHARMA")):
    info = {"PAN": pan, "AssesseeName": dict(zip(("FirstName", "MiddleName", "SurNameOrOrgName"), names))}
    body = {"PartA_GEN1": {"PersonalInfo": info}} if form == "ITR2" else {"PersonalInfo": info}
    p = tmp_path / f"{form}.json"
    p.write_text(json.dumps({"ITR": {form: body}}))
    return p


def test_name_from_itr_json_any_form(tmp_path):
    from payroll.features.tax_fetch.checks import name_from_itr_json
    assert name_from_itr_json(_itr(tmp_path, PAN, "ITR2"), PAN) == "RAVI KUMAR SHARMA"
    assert name_from_itr_json(_itr(tmp_path, PAN, "ITR1", ("RAVI", "", "SHARMA")), PAN) == "RAVI SHARMA"
    assert name_from_itr_json(_itr(tmp_path, "ZZZZZ9999Z"), PAN) == ""        # someone else's PAN
    (tmp_path / "bad.json").write_text("{nope")
    assert name_from_itr_json(tmp_path / "bad.json", PAN) == ""


def test_filed_returns_fill_in_a_missing_or_cut_short_name(tmp_path):
    from payroll.features.tax_fetch.agent import FiledReturnsResult, SavedFile

    def saved(kind, path):
        return SavedFile(kind=kind, pan=PAN, period="AY2026-27", path=str(path), size=1, sha256="x",
                         portal_filename="f", seconds=0)

    result = FiledReturnsResult(returns=[], years=[], files=[saved("itr_form", tmp_path / "f.pdf"),
                                                             saved("itr_json", _itr(tmp_path, PAN))])
    for before, after in ((None, "RAVI KUMAR SHARMA"), ("RAVI CHATTE...", "RAVI KUMAR SHARMA"),
                          ("ALREADY KNOWN", "ALREADY KNOWN")):
        agent = _fake_agent(tmp_path)
        agent.portal_name, agent._sensitive = before, [PAN]
        agent._name_from_returns(result, PAN)
        assert agent.portal_name == after
        if before is None:
            assert "RAVI KUMAR SHARMA" in agent._sensitive        # hidden from the LLM from now on
