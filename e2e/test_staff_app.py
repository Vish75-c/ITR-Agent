"""Browser test of the whole system, as in the plan's demo script.

Needs everything running (./start.sh). Uses the real dev database, so it creates real runs.
Staff password: $ITR_STAFF_PASSWORD, or .run/staff_password written by start.sh.
"""

import os
import time
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

APP = os.environ.get("ITR_APP_URL", "http://localhost:5173")
ROOT = Path(__file__).resolve().parents[1]


def staff_password():
    if os.environ.get("ITR_STAFF_PASSWORD"):
        return os.environ["ITR_STAFF_PASSWORD"]
    f = ROOT / ".run" / "staff_password"
    return f.read_text().strip() if f.exists() else None


def up(url):
    try:
        urllib.request.urlopen(url, timeout=2)
        return True
    except OSError:
        return False


pytestmark = [
    pytest.mark.skipif(not (up(APP) and up("http://localhost:8300/login")), reason="run ./start.sh first"),
    pytest.mark.skipif(staff_password() is None, reason="set ITR_STAFF_PASSWORD"),
]


@pytest.fixture(scope="module")
def page():
    with sync_playwright() as pw:
        p = pw.chromium.launch().new_context(viewport={"width": 1300, "height": 900}).new_page()
        p.goto(APP + "/login")        # the login form moved off the landing page to /login
        p.fill("#username", "staff")
        p.fill("#password", staff_password())
        p.click("#sign-in")
        p.wait_for_selector("#customers-table")
        yield p


def wait_finished(p, timeout=120):
    p.wait_for_selector("#run-progress")
    t0 = time.time()
    while time.time() - t0 < timeout:
        status = p.get_attribute("[data-status]", "data-status")
        if status in ("done", "stopped", "failed"):
            return status
        p.wait_for_timeout(300)
    raise AssertionError("run did not finish")


def wait_ready(p, pan, timeout=60):
    """A previous test's run for the same customer may still be finishing."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        p.goto(APP + "/customers")
        p.wait_for_selector("#customers-table")
        if p.locator(f"tr[data-pan={pan}] [data-action=fetch-ais]").is_enabled():
            return
        p.wait_for_timeout(1000)
    raise AssertionError(f"{pan} never became ready")


def test_fetch_ais_and_view_tables(page):
    wait_ready(page, "ABCDE1234F")
    page.click("tr[data-pan=ABCDE1234F] [data-action=fetch-ais]")
    assert wait_finished(page) == "done"
    page.click("text=Open AIS view")
    page.wait_for_selector("#ais-totals")
    assert "₹" in page.inner_text("#ais-totals") and page.locator("#ais-view table").count() >= 2


def test_fetch_filed_returns_and_open_a_file(page):
    wait_ready(page, "EFGPR7890P")
    page.click("tr[data-pan=EFGPR7890P] [data-action=fetch-returns]")
    assert wait_finished(page) == "done"
    page.click("text=Open filed returns")
    page.wait_for_selector("#filed-returns-view tbody tr")
    assert page.locator("#filed-returns-view .doc-buttons a").count() == 3     # the JSON of each return
    with page.expect_download() as d:
        page.locator("#filed-returns-view .doc-buttons a").first.click()
    assert d.value.suggested_filename.startswith("ITR")


def test_audit_log_groups_by_fetch_and_lists_file_opens(page):
    page.goto(APP + "/audit")
    page.wait_for_selector("#audit-table tbody tr.audit-run")       # each fetch is one row
    # opening a fetch reveals its own audit entries
    page.locator("#audit-table tbody tr.audit-run").first.click()
    page.wait_for_selector(".sub-audit tbody tr")
    # file opens are account activity (not tied to a fetch); shown under "other activity"
    page.click("text=Show other account activity")
    page.wait_for_selector("#other-activity-table tbody tr")
    top = page.locator("#other-activity-table tbody tr").first.inner_text()
    assert "staff" in top and "file opened" in top
