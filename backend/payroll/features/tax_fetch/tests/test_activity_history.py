"""A large AIS JSON the portal queued (ais_queued) is fetched later from Activity History (run #146)."""

import pytest

from payroll.features.tax_fetch import AgentConfig, AgentStopped, TaxPortalAgent
from payroll.features.tax_fetch.agent import AisResult, SavedFile
from payroll.features.tax_fetch.real_portal import (
    PortalStop, download_from_activity_history, open_activity_history)
from payroll.features.tax_fetch.worker import RunExecutor

AIS_URL = "https://ais.insight.gov.in/complianceportal/ais/home"
FILE_URL = "https://ais.insight.gov.in/files/"
REF = "512202612115046"


def _row(ref, fy, ready):
    action = (f'<a href="{FILE_URL}{ref}.json" title="Download"><mat-icon>file_download</mat-icon></a>'
              if ready else "In progress")
    return f"<tr><td>{ref}</td><td>AIS JSON (for AIS Utility)</td><td>F.Y. {fy}</td><td>{action}</td></tr>"


def _page(rows):
    return f"""<!doctype html><html><body>
<nav><a href="#" id="ah">Activity History</a></nav>
<div id="list"></div>
<script>
document.getElementById('ah').onclick = (e) => {{
  e.preventDefault();
  document.getElementById('list').innerHTML =
    '<table><tr><th>Reference ID</th><th>File</th><th>Year</th><th>Action</th></tr>{''.join(rows)}</table>';
}};
</script></body></html>"""


@pytest.fixture
def tab():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()
        yield page
        browser.close()


def _serve(tab, rows):
    def handle(route):
        url = route.request.url
        if url.startswith(FILE_URL):
            return route.fulfill(status=200, body=b'{"encrypted": "x"}', headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition": f'attachment; filename="{url.rsplit("/", 1)[1]}"'})
        if url.startswith(AIS_URL):
            return route.fulfill(status=200, content_type="text/html", body=_page(rows))
        return route.abort()
    tab.context.route("**/*", handle)
    tab.goto(AIS_URL)
    log = []
    open_activity_history(tab, log.append)
    return log


def test_downloads_the_queued_file_by_its_reference_id(tab):
    log = _serve(tab, [_row("999", "2024-25", True), _row(REF, "2025-26", True)])
    dl = download_from_activity_history(tab, log.append, ref=REF, fy="2025-26")
    assert dl.suggested_filename == f"{REF}.json"
    assert any(f"Reference ID {REF}" in m for m in log)


def test_not_ready_yet_uses_an_earlier_ready_request_for_the_same_year(tab):
    log = _serve(tab, [_row(REF, "2025-26", False), _row("111", "2025-26", True), _row("222", "2024-25", True)])
    dl = download_from_activity_history(tab, log.append, ref=REF, fy="2025-26")
    assert dl.suggested_filename == "111.json"           # same year, not FY 2024-25's file
    assert any("an earlier request for FY 2025-26" in m for m in log)


def test_still_being_prepared_stays_queued(tab):
    log = _serve(tab, [_row(REF, "2025-26", False), _row("222", "2024-25", True)])
    with pytest.raises(PortalStop) as e:
        download_from_activity_history(tab, log.append, ref=REF, fy="2025-26")
    assert e.value.code == "ais_queued" and "still being prepared" in e.value.message


def test_not_listed_stays_queued(tab):
    log = _serve(tab, [_row("222", "2024-25", True)])
    with pytest.raises(PortalStop) as e:
        download_from_activity_history(tab, log.append, ref=REF, fy="2025-26")
    assert e.value.code == "ais_queued" and "not in Activity History" in e.value.message


# ------------------------------------------------------------ agent: remembering what was queued

def test_fetch_ais_all_remembers_the_reference_id_of_each_queued_year(tmp_path, monkeypatch):
    agent = TaxPortalAgent(AgentConfig(portal_url="https://www.incometax.gov.in/iec/foportal",
                                       media_dir=tmp_path), on_step=lambda ev: None)
    monkeypatch.setattr(agent, "_screenshot", lambda label: None)
    monkeypatch.setattr(agent, "_ais_years", lambda: ["2026-27", "2025-26"])

    def fetch_ais(fy):
        if fy == "2025-26":
            raise agent._stop("ais_queued", f"The AIS is too large ... (Reference ID {REF}) under 'Activity History'.")
        return SavedFile(kind="ais_pdf", pan="P", period=f"FY{fy}", path="x", size=1, sha256="s",
                         portal_filename="f", seconds=1)
    monkeypatch.setattr(agent, "fetch_ais", fetch_ais)
    result = agent.fetch_ais_all()
    assert result.failed == ["FY 2025-26: ais_queued"]
    assert agent.ais_queued == {"2025-26": REF}


# ------------------------------------------------------------ worker: merging into the AIS summary

class _Agent:
    def __init__(self, queued):
        self.ais_queued = queued
        self.records = []

    def _record(self, *a):
        self.records.append(a)


def _executor():
    return RunExecutor.__new__(RunExecutor)        # _with_queued needs no DB or thread


AIS = {"years": ["2026-27"], "files": 1, "new": 1, "unchanged": 0,
       "failed": ["FY 2025-26: ais_queued", "FY 2024-25: ais_queued"]}


def test_fetched_years_move_from_failed_to_fetched():
    saved = SavedFile(kind="ais", pan="P", period="FY2025-26", path="x", size=1, sha256="s",
                      portal_filename="f", seconds=1)
    got = AisResult(files=[saved], years=["2025-26"], failed=["FY 2024-25: ais_queued"])
    out = _executor()._with_queued(_Agent({"2025-26": REF, "2024-25": None}), AIS, lambda: got)
    assert out["years"] == ["2026-27", "2025-26"] and out["files"] == 2 and out["new"] == 2
    assert out["failed"] == ["FY 2024-25: ais_queued"]
    assert out["from_activity_history"] == ["2025-26"]


def test_nothing_queued_does_not_open_activity_history():
    def boom():
        raise AssertionError("should not be called")
    assert _executor()._with_queued(_Agent({}), AIS, boom) is AIS


def test_activity_history_failing_keeps_the_run_but_a_dead_session_still_ends_it():
    agent = _Agent({"2025-26": REF})

    def missing():
        raise AgentStopped("ais_queued", "Could not find Activity History")
    assert _executor()._with_queued(agent, AIS, missing) is AIS
    assert "stay not fetched" in agent.records[-1][2]

    def dead():
        raise AgentStopped("session_expired", "logged out")
    with pytest.raises(AgentStopped):
        _executor()._with_queued(agent, AIS, dead)
