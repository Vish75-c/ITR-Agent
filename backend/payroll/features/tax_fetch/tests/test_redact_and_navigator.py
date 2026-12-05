from types import SimpleNamespace

from payroll.features.tax_fetch.navigator import ClaudeNavigator, Decision, Element, build_prompt
from payroll.features.tax_fetch.redact import redact, scan_for_pii


def test_redact_hides_personal_data():
    text = ("Welcome back, Priya Menon. PAN BCDPM5678L (BCXXXXX78L). Salary ₹19,23,000, TDS 2,61,108. "
            "Ack 338419413257017, mobile XXXXXX0002, mail priya.menon@example.com")
    out = redact(text, ["BCDPM5678L", "Priya Menon"])
    for secret in ("Priya", "Menon", "BCDPM5678L", "BCXXXXX78L", "19,23,000", "2,61,108",
                   "338419413257017", "0002", "priya.menon@example.com"):
        assert secret not in out, secret
    assert "Welcome back" in out and "AY 2026-27" == redact("AY 2026-27")


def test_scan_for_pii_flags_identity_only():
    # Real identifiers trip the guard; redacted text and ordinary numbers/section codes do not.
    assert scan_for_pii("PAN BCDPM5678L here") == ["PAN"]
    assert scan_for_pii("mail priya.menon@example.com") == ["email"]
    assert scan_for_pii("Aadhaar 1234 5678 9012") == ["Aadhaar"]
    assert scan_for_pii("Welcome Priya Menon", ["BCDPM5678L", "Priya Menon"]) == ["identity"]
    # Clean: placeholders, a bare acknowledgement number, a section code, a financial year.
    assert scan_for_pii("Welcome back [NAME]. PAN [PAN]. Filed u/s 139(1) for AY 2026-27") == []
    assert scan_for_pii("Ack 338419413257017 under e-File", ["BCDPM5678L", "Priya Menon"]) == []


def test_pii_guard_scrubs_anything_redaction_missed_before_the_llm():
    # Build an agent far enough to exercise _guard_llm_payload with raw PII in the elements, as if
    # _collect had failed to redact. The guard must scrub it so the navigator never sees identity.
    from payroll.features.tax_fetch.agent import TaxPortalAgent
    from payroll.features.tax_fetch.config import AgentConfig
    agent = TaxPortalAgent.__new__(TaxPortalAgent)
    agent._sensitive = ["BCDPM5678L", "Priya Menon"]
    agent._pii_scrubs = 0
    agent._records = []
    agent._record = lambda *a, **k: agent._records.append(a)
    raw = [Element(1, "button", "Download for Priya Menon (BCDPM5678L)"),
           Element(2, "link", "mail priya.menon@example.com", options=("Aadhaar 1234 5678 9012",))]
    pt, els, hist, tabs = agent._guard_llm_payload(
        "Reach View Filed Returns", "Welcome Priya Menon, PAN BCDPM5678L", raw,
        ["On 'Priya Menon' you clicked"], ["https://portal/ Priya Menon"])
    leaked = scan_for_pii(" ".join([pt, *(e.text for e in els), *(o for e in els for o in e.options),
                                    *hist, *tabs]), agent._sensitive)
    assert leaked == [], leaked
    assert agent._pii_scrubs == 1
    for secret in ("Priya", "Menon", "BCDPM5678L", "priya.menon@example.com", "1234 5678 9012"):
        assert all(secret not in x for x in [pt, *hist, *tabs] + [e.text for e in els]
                   + [o for e in els for o in e.options]), secret


def test_pii_guard_also_blocks_the_password():
    # The password is never on screen, but if it ever were, the guard must remove it too.
    from payroll.features.tax_fetch.agent import TaxPortalAgent
    agent = TaxPortalAgent.__new__(TaxPortalAgent)
    agent._sensitive = ["BCDPM5678L", "Priya Menon"]
    agent._password = "s3cret-Pass"
    agent._pii_scrubs = 0
    agent._record = lambda *a, **k: None
    pt, els, hist, tabs = agent._guard_llm_payload(
        "Log in", "Your password S3CRET-PASS was saved", [Element(1, "button", "Show s3cret-Pass")], [], [])
    sent = " ".join([pt, *(e.text for e in els)]).lower()
    assert "s3cret-pass" not in sent and "[secret]" in sent
    assert agent._pii_scrubs == 1


class FakeMessages:
    def __init__(self, response):
        self.response = response
        self.kwargs = None

    def parse(self, **kwargs):
        self.kwargs = kwargs
        return self.response


def fake_client(response):
    msgs = FakeMessages(response)
    return SimpleNamespace(beta=SimpleNamespace(messages=msgs)), msgs


def test_claude_navigator_request_shape():
    decision = Decision(action="click", element=2, reason="closes the popup")
    client, msgs = fake_client(SimpleNamespace(stop_reason="end_turn", parsed_output=decision))
    nav = ClaudeNavigator(client=client)
    els = [Element(1, "button", "Review details"), Element(2, "button", "Remind me later")]
    assert nav.decide("Reach AIS", "Important notice [PAN]", els) == decision
    kw = msgs.kwargs
    assert kw["model"] == "claude-opus-5-5" and kw["output_format"] is Decision
    assert kw["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in kw["betas"]
    assert "[2] button: Remind me later" in kw["messages"][0]["content"]


def test_refusal_becomes_unsure():
    client, _ = fake_client(SimpleNamespace(stop_reason="refusal", parsed_output=None))
    d = ClaudeNavigator(client=client).decide("goal", "text", [])
    assert d.action == "unsure"


def test_prompt_lists_elements():
    p = build_prompt("Reach AIS", "text", [Element(1, "a", "AIS")])
    assert "Goal: Reach AIS" in p and "[1] a: AIS" in p


def test_missing_credentials_become_navigator_error():
    import pytest
    from payroll.features.tax_fetch.navigator import NavigatorError

    class NoCreds:
        def parse(self, **kw):
            raise TypeError('"Could not resolve authentication method. Expected one of api_key..."')

    nav = ClaudeNavigator(client=SimpleNamespace(beta=SimpleNamespace(messages=NoCreds())))
    with pytest.raises(NavigatorError, match="ANTHROPIC_API_KEY"):
        nav.decide("goal", "text", [])


def test_cli_navigator():
    import json
    from payroll.features.tax_fetch.navigator import ClaudeCliNavigator, NavigatorError
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["input"] = cmd, kw["input"]
        out = {"subtype": "success", "is_error": False,
               "structured_output": {"action": "click", "element": 2, "reason": "closes it"}}
        return SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr="")

    d = ClaudeCliNavigator(run=fake_run).decide("Reach AIS", "notice", [Element(2, "button", "Remind me later")])
    assert d.action == "click" and d.element == 2
    cmd = seen["cmd"]
    assert cmd[:2] == ["claude", "-p"] and cmd[cmd.index("--tools") + 1] == ""  # no tools at all
    assert "--json-schema" in cmd and "[2] button: Remind me later" in seen["input"]

    bad = lambda cmd, **kw: SimpleNamespace(returncode=1, stdout="", stderr="not logged in")
    import pytest
    with pytest.raises(NavigatorError, match="not logged in"):
        ClaudeCliNavigator(run=bad).decide("g", "t", [])


def test_cli_captcha_reader():
    import json
    from payroll.features.tax_fetch.navigator import ClaudeCliCaptchaReader, CaptchaUnavailable
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["input"] = cmd, kw["input"]
        out = {"subtype": "success", "is_error": False, "structured_output": {"text": "k7 mpn4", "confident": True}}
        return SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr="")

    answer = ClaudeCliCaptchaReader(run=fake_run).read(b"\x89PNG-bytes")
    assert answer == "K7MPN4"                                   # upper-cased, spaces stripped
    cmd = seen["cmd"]
    assert cmd[:2] == ["claude", "-p"] and cmd[cmd.index("--tools") + 1] == ""   # no tools at all
    assert "--json-schema" in cmd
    img = seen["input"].split("@", 1)[1].split()[0]             # the @-mentioned image path
    assert img.endswith("captcha.png")

    # "I cannot read it" (confident false) comes back as an empty string, not an error.
    unsure = lambda cmd, **kw: SimpleNamespace(
        returncode=0, stderr="",
        stdout=json.dumps({"subtype": "success", "is_error": False,
                           "structured_output": {"text": "", "confident": False}}))
    assert ClaudeCliCaptchaReader(run=unsure).read(b"x") == ""

    # The CLI failing to run is surfaced so the caller can fall back to a person.
    import pytest
    bad = lambda cmd, **kw: SimpleNamespace(returncode=1, stdout="", stderr="not logged in")
    with pytest.raises(CaptchaUnavailable, match="not logged in"):
        ClaudeCliCaptchaReader(run=bad).read(b"x")


def test_make_captcha_reader():
    from payroll.features.tax_fetch.navigator import make_captcha_reader, ClaudeCliCaptchaReader
    assert make_captcha_reader("none") is None
    assert isinstance(make_captcha_reader("cli"), ClaudeCliCaptchaReader)



def test_prompt_marks_menus_and_lists_history():
    els = [Element(1, "button", "e-File", opens_menu=True, menu_open=True),
           Element(2, "button", "Income Tax Returns", opens_menu=True), Element(3, "a", "AIS")]
    p = build_prompt("Reach View Filed Returns", "text", els, ["On page 'ais' you opened the menu 'e-File'."])
    assert "[1] button (menu, already open): e-File" in p
    assert "[2] button (opens a menu): Income Tax Returns" in p and "[3] a: AIS" in p
    assert "1. On page 'ais' you opened the menu 'e-File'." in p


# ------------------------------------------------------------------------ Groq navigator

import io as _io
import json as _json

import pytest

from payroll.features.tax_fetch.navigator import GroqNavigator, NavigatorError, make_navigator as _make_navigator


class _FakeGroq:
    """Stands in for urllib's urlopen: records the request, answers like Groq."""

    def __init__(self, content='{"action":"click","element":2,"option":null,"reason":"AIS link"}',
                 finish="stop", error=None):
        self.content, self.finish, self.error, self.requests = content, finish, error, []

    def __call__(self, req, timeout=None):
        self.requests.append(_json.loads(req.data))
        if self.error:
            raise self.error
        body = {"choices": [{"finish_reason": self.finish, "message": {"content": self.content}}]}
        return _io.BytesIO(_json.dumps(body).encode())


def test_groq_navigator_returns_a_decision_with_strict_json():
    fake = _FakeGroq()
    nav = GroqNavigator(api_key="k", opener=fake)
    d = nav.decide("Open AIS", "[NAME] dashboard", [Element(1, "link", "Dashboard"), Element(2, "link", "AIS")])
    assert d.action == "click" and d.element == 2
    sent = fake.requests[0]
    assert sent["model"] == "openai/gpt-oss-120b" and sent["temperature"] == 0
    assert sent["response_format"]["json_schema"]["strict"] is True
    assert "[NAME] dashboard" in sent["messages"][1]["content"]


def test_groq_navigator_says_unsure_on_a_bad_or_cut_reply():
    assert GroqNavigator(api_key="k", opener=_FakeGroq(content="not json")).decide("g", "", []).action == "unsure"
    assert GroqNavigator(api_key="k", opener=_FakeGroq(finish="length")).locate("g", "", []).action == "unsure"


def test_groq_navigator_errors_are_navigator_errors():
    import urllib.error
    with pytest.raises(NavigatorError, match="GROQ_API_KEY"):
        GroqNavigator(api_key="").decide("g", "", [])
    bad_key = urllib.error.HTTPError(GroqNavigator.__module__, 401, "no", {}, _io.BytesIO(b"{}"))
    with pytest.raises(NavigatorError, match="invalid"):
        GroqNavigator(api_key="k", opener=_FakeGroq(error=bad_key)).decide("g", "", [])


def test_make_navigator_picks_groq(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "k")
    assert isinstance(_make_navigator("auto"), GroqNavigator)
    nav = _make_navigator("groq", model="claude-opus-5-5")        # a Claude model name is ignored
    assert isinstance(nav, GroqNavigator) and nav.model == "openai/gpt-oss-120b"
