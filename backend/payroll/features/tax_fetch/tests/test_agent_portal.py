"""End-to-end tests against the running TaxDesk (mock) portal (./mock_tax_portal/start.sh).

Skipped when the portal is not reachable. Uses a scripted navigator in place of Claude,
so no API key is needed; the scripted navigator also checks what the LLM would be sent.
"""

import os
import re
import time
import urllib.request

import pytest

from payroll.features.tax_fetch import AgentConfig, AgentStopped, Credentials, TaxPortalAgent
from payroll.features.tax_fetch.navigator import Decision

PORTAL = os.environ.get("TAX_PORTAL_URL", "http://localhost:8300")
PASSWORD = "Test@1234"


def portal_up():
    try:
        urllib.request.urlopen(PORTAL + "/login", timeout=2)
        return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not portal_up(), reason="mock portal not running")


@pytest.fixture(autouse=True)
def pace():
    yield
    time.sleep(2)  # keep the suite under the portal's rate limit


class ScriptedNavigator:
    """Clicks the first element whose text contains `pick`; records what it was shown."""

    def __init__(self, pick=None):
        self.pick = pick
        self.calls = []

    def decide(self, goal, page_text, elements, history=(), tabs=()):
        self.calls.append((goal, page_text, elements))
        for e in elements:
            if self.pick and self.pick.lower() in e.text.lower():
                return Decision(action="click", element=e.ref, reason=f"'{e.text}' closes the notice")
        return Decision(action="unsure", element=None, reason="nothing fits")


def run(pan, password=PASSWORD, navigator=None, tmp_path=None, **cfg):
    cfg.setdefault("navigation", "fixed")
    cfg.setdefault("ais_docs", ("json",))      # the AIS PDF has its own test
    config = AgentConfig(portal_url=PORTAL, screenshot_dir=tmp_path, **cfg)
    with TaxPortalAgent(config, navigator=navigator) as agent:
        agent.login(Credentials(pan, password))
        agent.open_ais()
        return agent


def test_plain_user_reaches_ais_without_llm(tmp_path):
    nav = ScriptedNavigator()
    agent = run("ABCDE1234F", navigator=nav, tmp_path=tmp_path)
    assert agent.llm_steps == 0 and nav.calls == []
    assert [s["step"] for s in agent.steps if s["status"] == "done"] == ["start", "login", "open_ais"]


def test_notice_popup_handled_by_llm_with_redacted_text(tmp_path):
    nav = ScriptedNavigator(pick="remind me later")
    agent = run("BCDPM5678L", navigator=nav, tmp_path=tmp_path)
    assert agent.llm_steps == 1
    goal, page_text, elements = nav.calls[0]
    assert "AIS" in goal
    assert "notice" in page_text.lower() or "contact details" in page_text.lower()
    shown = page_text + " ".join(e.text for e in elements)
    assert "BCDPM5678L" not in shown and "Priya" not in shown and PASSWORD not in shown
    # only the popup's own buttons are offered while it blocks the page
    assert sorted(e.text for e in elements) == ["Remind me later", "Review details"]


def test_notice_popup_without_llm_stops_with_screenshot(tmp_path):
    with pytest.raises(AgentStopped) as e:
        run("DEFPN3456N", navigator=None, tmp_path=tmp_path)
    assert e.value.code == "unexpected_screen" and os.path.exists(e.value.screenshot)


def test_unsure_llm_stops(tmp_path):
    with pytest.raises(AgentStopped) as e:
        run("BCDPM5678L", navigator=ScriptedNavigator(pick=None), tmp_path=tmp_path)
    assert e.value.code == "llm_unsure" and os.path.exists(e.value.screenshot)


def test_llm_choice_must_be_a_real_element(tmp_path):
    class Bad:
        def decide(self, goal, text, elements, history=(), tabs=()):
            return Decision(action="click", element=999, reason="made up")
    with pytest.raises(AgentStopped) as e:
        run("BCDPM5678L", navigator=Bad(), tmp_path=tmp_path)
    assert e.value.code == "llm_unsure"


def test_otp_user(tmp_path):
    agent = run("CDEPK9012M", tmp_path=tmp_path)
    assert any(s["step"] == "otp" for s in agent.steps)


def test_wrong_password_stops_without_retry(tmp_path):
    with pytest.raises(AgentStopped) as e:
        run("FGHPJ2345Q", password="wrong", tmp_path=tmp_path)
    assert e.value.code == "wrong_password" and "2 attempts remaining" in e.value.message
    # one attempt only: the next run with the right password still works (not locked)
    run("FGHPJ2345Q", tmp_path=tmp_path)


def test_unknown_pan(tmp_path):
    with pytest.raises(AgentStopped) as e:
        run("ZZZPZ9999Z", tmp_path=tmp_path)
    assert e.value.code == "unknown_pan"


def test_page_rerender_during_llm_call(tmp_path):
    """The page re-rendered while Claude was thinking: the agent must find the button again."""
    config = AgentConfig(portal_url=PORTAL, screenshot_dir=tmp_path, navigation="fixed", ais_docs=("json",))
    holder = {}

    class RerenderingNavigator(ScriptedNavigator):
        def decide(self, goal, page_text, elements, history=(), tabs=()):
            holder["agent"].page.evaluate(
                "document.querySelectorAll('[data-agent-ref]').forEach(e => e.removeAttribute('data-agent-ref'))")
            return super().decide(goal, page_text, elements, history)

    with TaxPortalAgent(config, navigator=RerenderingNavigator(pick="remind me later")) as agent:
        holder["agent"] = agent
        agent.login(Credentials("BCDPM5678L", PASSWORD))
        agent.open_ais()
    assert agent.llm_steps == 1


# ---------------------------------------------------------------- phase 5: AIS download

import json as _json


def fetch(pan, tmp_path, fy=None, navigator=None, ask_human=None, captcha_reader=None, **cfg):
    """captcha_reader: stands in for the machine reader (Claude Code) in auto CAPTCHA mode."""
    cfg.setdefault("navigation", "fixed")
    cfg.setdefault("ais_docs", ("json",))      # the AIS PDF has its own test
    config = AgentConfig(portal_url=PORTAL, screenshot_dir=tmp_path / "screens", media_dir=tmp_path / "media", **cfg)
    with TaxPortalAgent(config, navigator=navigator, ask_human=ask_human) as agent:
        if captcha_reader is not None:
            agent._captcha_reader, agent._captcha_reader_built = captcha_reader, True
        agent.login(Credentials(pan, PASSWORD))
        return agent, agent.fetch_ais(fy)


def test_fetch_ais_test_mode(tmp_path):
    agent, saved = fetch("ABCDE1234F", tmp_path, fy="2024-25")
    path = tmp_path / "media" / "ABCDE1234F" / "FY2024-25"
    assert saved.path.startswith(str(path)) and saved.portal_filename == "AIS_ABCDE1234F_2024-25.json"
    data = _json.loads(open(saved.path).read())
    assert data["pan"] == "ABCDE1234F" and data["financial_year"] == "2024-25"
    assert saved.size == os.path.getsize(saved.path) and len(saved.sha256) == 64
    done = [s["step"] for s in agent.steps if s["status"] == "done"]
    assert done == ["start", "login", "open_ais", "select_fy", "captcha", "download", "saved", "check"]


def test_fetch_ais_json_and_pdf(tmp_path):
    agent, saved = fetch("ABCDE1234F", tmp_path, fy="2024-25", ais_docs=("json", "pdf"))
    folder = tmp_path / "media" / "ABCDE1234F" / "FY2024-25"
    assert saved.kind == "ais" and saved.path.endswith(".json")
    assert [c.kind for c in saved.companions] == ["ais_pdf"] and saved.notes == []
    pdf = saved.companions[0]
    assert pdf.path.startswith(str(folder)) and pdf.path.endswith(".pdf") and pdf.period == "FY2024-25"
    assert open(pdf.path, "rb").read(5) == b"%PDF-"


def test_fetch_ais_after_notice_popup(tmp_path):
    agent, saved = fetch("DEFPN3456N", tmp_path, navigator=ScriptedNavigator(pick="remind me later"))
    assert agent.llm_steps == 1 and saved.period == "FY2025-26"


def test_fetch_ais_human_captcha_retry(tmp_path):
    answers = iter(["WRONG1", "TEST01"])  # the person mistypes once
    images = []

    def person(kind, prompt, image):
        assert kind == "captcha"
        images.append(image)
        return next(answers)

    agent, saved = fetch("EFGPR7890P", tmp_path, ask_human=person, captcha_mode="human")
    assert len(images) == 2 and all(i[:4] == b"\x89PNG" for i in images)
    assert any(s["status"] == "retry" for s in agent.steps)
    assert os.path.exists(saved.path)


def test_fetch_ais_human_captcha_without_person(tmp_path):
    with pytest.raises(AgentStopped) as e:
        fetch("ABCDE1234F", tmp_path, captcha_mode="human")
    assert e.value.code == "captcha_needed"


class FakeOcr:
    """Answers in turn, like a machine CAPTCHA reader; records the images it was given."""
    name = "Fake reader"

    def __init__(self, *answers):
        self.answers, self.images = list(answers), []

    def read(self, image):
        self.images.append(image)
        return self.answers.pop(0)


def test_fetch_ais_ocr_captcha_retries_on_a_fresh_image(tmp_path):
    ocr = FakeOcr("WRONG1", "TEST01")
    agent, saved = fetch("ABCDE1234F", tmp_path, captcha_mode="auto", captcha_reader=ocr)
    assert len(ocr.images) == 2 and all(i[:4] == b"\x89PNG" for i in ocr.images)
    assert ocr.images[0] != ocr.images[1]                      # the rejection brought a new picture
    details = " ".join(s["detail"] for s in agent.steps)
    assert "reading it with Fake reader" in details and "Fake reader read the CAPTCHA image" in details
    assert os.path.exists(saved.path)


def test_fetch_ais_ocr_hands_over_to_a_person(tmp_path):
    ocr = FakeOcr("WRONG1", "WRONG2")
    asked = []

    def person(kind, prompt, image):
        asked.append(kind)
        return "TEST01"

    agent, saved = fetch("ABCDE1234F", tmp_path, captcha_mode="auto", captcha_reader=ocr,
                         captcha_machine_tries=2, ask_human=person)
    assert len(ocr.images) == 2 and asked == ["captcha"]
    assert any("did not get the CAPTCHA through; asking a person" in s["detail"] for s in agent.steps)
    assert os.path.exists(saved.path)


def test_fetch_ais_ocr_gives_up_without_a_person(tmp_path):
    with pytest.raises(AgentStopped) as e:
        fetch("ABCDE1234F", tmp_path, captcha_mode="auto", captcha_reader=FakeOcr("A", "B"), captcha_machine_tries=2)
    assert e.value.code == "captcha_rejected"


def test_fetch_ais_wrong_test_answer_stops(tmp_path):
    with pytest.raises(AgentStopped) as e:
        fetch("ABCDE1234F", tmp_path, test_captcha="NOPE00")
    assert e.value.code == "captcha_rejected"
    assert not (tmp_path / "media" / "ABCDE1234F").exists()


def test_fetch_ais_unknown_year(tmp_path):
    with pytest.raises(AgentStopped) as e:
        fetch("ABCDE1234F", tmp_path, fy="1999-00")
    assert e.value.code == "fy_not_available"


# ------------------------------------------------------- phase 5b: filed returns

def fetch_returns(pan, tmp_path, years=3, navigator=None, media=None, navigation="fixed",
                  docs=("form", "receipt", "json"), skip_saved=True, form_from_json=False):
    """docs: the portal's three documents (the default is receipt + JSON, with the ITR PDF built
    from the JSON: form_from_json=True). skip_saved=False always downloads, even when a copy is saved."""
    media = media or tmp_path / "media"
    config = AgentConfig(portal_url=PORTAL, screenshot_dir=tmp_path / "screens", media_dir=media,
                         navigation=navigation, return_docs=docs, skip_saved_returns=skip_saved, ais_docs=("json",),
                         return_form_from_json=form_from_json)
    with TaxPortalAgent(config, navigator=navigator) as agent:
        agent.login(Credentials(pan, PASSWORD))
        return agent, agent.fetch_filed_returns(years)


def test_fetch_filed_returns_all_years(tmp_path):
    agent, res = fetch_returns("ABCDE1234F", tmp_path)
    assert res.years == sorted(res.years, reverse=True) and len(res.years) == 3
    assert len(res.files) == 9 and len(res.new_files) == 9
    for card in res.returns:
        folder = tmp_path / "media" / "ABCDE1234F" / f"AY{card['assessment_year']}"
        ack, form = card["ack_no"], card["itr_form"]
        assert sorted(p.name for p in folder.iterdir()) == sorted(
            [f"ITR_{form}_{ack}.pdf", f"ITR-V_{ack}.pdf", f"ITR_{form}_{ack}.json"])
        assert card["filing_date"] and card["status"]
    # default portal setting: only Download JSON asks for a CAPTCHA -> one per year
    assert sum(1 for s in agent.steps if s["step"] == "captcha" and s["status"] == "done") == 3


def test_second_fetch_stores_nothing_new_and_revision_is_versioned(tmp_path):
    media = tmp_path / "media"
    _, first = fetch_returns("EFGPR7890P", tmp_path, years=1, media=media)
    time.sleep(2)
    _, second = fetch_returns("EFGPR7890P", tmp_path, years=1, media=media)
    assert len(first.new_files) == 3 and len(second.new_files) == 0

    # Pretend the portal now serves a revised JSON: the stored copy no longer matches.
    # (Downloading again needs skip_saved=False: by default a saved copy is reused.)
    stored_json = next(p for p in (f.path for f in first.files) if p.endswith(".json"))
    with open(stored_json, "a") as f:
        f.write("\n")
    time.sleep(2)
    _, third = fetch_returns("EFGPR7890P", tmp_path, years=1, media=media, skip_saved=False)
    new = [f for f in third.new_files]
    assert len(new) == 1 and new[0].path.endswith("_v2.json")
    assert os.path.exists(stored_json)  # the old version is kept


def test_fetch_returns_default_builds_the_itr_pdf_from_the_json(tmp_path):
    media = tmp_path / "media"
    agent, res = fetch_returns("ABCDE1234F", tmp_path, docs=AgentConfig().return_docs, form_from_json=True,
                               media=media)
    assert AgentConfig().return_docs == ("receipt", "json") and AgentConfig().return_form_from_json
    assert [f.kind for f in res.files] == ["itr_receipt", "itr_json", "itr_form_json"] * 3
    assert not any("Download Form" in s["detail"] for s in agent.steps)          # never asked the portal
    for card in res.returns:
        folder = media / "ABCDE1234F" / f"AY{card['assessment_year']}"
        ack, form = card["ack_no"], card["itr_form"]
        assert sorted(p.name for p in folder.iterdir()) == sorted(
            [f"ITR-V_{ack}.pdf", f"ITR_{form}_{ack}.json", f"ITR_{form}_{ack}_from-json.pdf"])
        pdf = (folder / f"ITR_{form}_{ack}_from-json.pdf").read_bytes()
        assert pdf[:5] == b"%PDF-" and (folder / f"ITR_{form}_{ack}_from-json.pdf").stat().st_mode & 0o777 == 0o600
    built = [f for f in res.files if f.kind == "itr_form_json"]
    assert all(f.details["built_from"].endswith(".json") and not f.unchanged for f in built)

    # Again: everything is already saved, the PDFs are reused (not rebuilt).
    time.sleep(2)
    _, again = fetch_returns("ABCDE1234F", tmp_path, docs=AgentConfig().return_docs, form_from_json=True,
                             media=media)
    assert len(again.files) == 9 and again.new_files == []


def test_fetch_returns_newest_year_only(tmp_path):
    _, res = fetch_returns("FGHPJ2345Q", tmp_path, years=1)
    assert res.years == [res.returns[0]["assessment_year"]] and len(res.files) == 3


def test_fetch_returns_after_notice_popup_two_years(tmp_path):
    agent, res = fetch_returns("DEFPN3456N", tmp_path, years=3, navigator=ScriptedNavigator(pick="remind me later"))
    assert agent.llm_steps == 1
    assert len(res.returns) == 2 and len(res.years) == 2 and len(res.files) == 6


# ------------------------------------------- AI-chosen navigation (navigation="llm")

class RuleNavigator:
    """Stands in for Claude: picks what a sensible person would, by visible text only."""

    PREFS = {
        "ais": ["remind me later", "^ais$", "annual information statement"],
        "returns": ["remind me later", "view filed returns", "income tax returns", "e-file"],
    }

    def __init__(self):
        self.calls = []

    def decide(self, goal, page_text, elements, history=(), tabs=()):
        self.calls.append({"goal": goal, "history": list(history), "elements": elements})
        prefs = self.PREFS["returns" if "Filed Returns" in goal else "ais"]
        for pattern in prefs:
            for e in elements:
                text = e.text.lower().replace("▾", "").replace("▸", "").replace("→", "").strip()
                if re.search(pattern, text) and not e.menu_open:
                    return Decision(action="click", element=e.ref, reason=f"{e.text} leads there")
        return Decision(action="unsure", element=None, reason="nothing fits")


def test_llm_navigation_ais_every_move_chosen(tmp_path):
    nav = RuleNavigator()
    agent, saved = fetch("BCDPM5678L", tmp_path, navigator=nav, navigation="llm")
    moves = [s["detail"] for s in agent.steps if s["step"] == "llm"]
    assert agent.llm_steps == 2 and "Remind me later" in moves[0] and "AIS" in moves[1]
    assert nav.calls[1]["history"] == ["On 'dashboard' you clicked 'Remind me later'; now on 'dashboard'."]
    assert os.path.exists(saved.path)


def test_llm_navigation_filed_returns_through_hover_menus(tmp_path):
    """From the AIS page there is no shortcut: the LLM must open e-File, then Income Tax Returns."""
    nav = RuleNavigator()
    config = AgentConfig(portal_url=PORTAL, screenshot_dir=tmp_path, media_dir=tmp_path / "media", navigation="llm",
                         ais_docs=("json",))
    with TaxPortalAgent(config, navigator=nav) as agent:
        agent.login(Credentials("ABCDE1234F", PASSWORD))
        agent.open_ais()
        before = agent.llm_steps
        res = agent.fetch_filed_returns(1)
    moves = [s["detail"] for s in agent.steps if s["step"] == "llm"][before:]
    assert agent.llm_steps - before == 3
    assert moves[0].startswith("LLM opened the menu 'e-File")
    assert moves[1].startswith("LLM opened the menu 'Income Tax Returns")
    assert moves[2].startswith("LLM clicked 'View Filed Returns'")
    # the LLM is told which menu is already open, and what it did before
    last = nav.calls[-1]
    assert any(e.menu_open for e in last["elements"]) and len(last["history"]) == 2
    # default: receipt and JSON from the portal, the ITR PDF built from the JSON
    assert [f.kind for f in res.files] == ["itr_receipt", "itr_json", "itr_form_json"]


def test_llm_navigation_without_llm_falls_back_to_fixed_route(tmp_path):
    agent = run("ABCDE1234F", navigator=None, tmp_path=tmp_path, navigation="llm")
    assert any(s["step"] == "llm" and s["status"] == "skipped" for s in agent.steps)
