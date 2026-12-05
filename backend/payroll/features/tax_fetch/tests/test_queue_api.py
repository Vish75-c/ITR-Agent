"""Phase 6: services, API and the worker (the worker tests need the mock portal running)."""

import os
import threading
import time
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from payroll.features.tax_fetch import services
from payroll.features.tax_fetch.models import (AuditEvent, FetchedFile, FetchRun, FiledReturn, HumanRequest,
                                               RunStep, TaxCustomer)
from payroll.features.tax_fetch.worker import RunExecutor

from .test_agent_portal import PORTAL, RuleNavigator, ScriptedNavigator, portal_up

PASSWORD = "Test@1234"
needs_portal = pytest.mark.skipif(not portal_up(), reason="mock portal not running")


@pytest.fixture(autouse=True)
def private_media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    settings.TAX_FETCH = {**settings.TAX_FETCH, "MEDIA_DIR": tmp_path / "tax_fetch", "PORTAL_URL": PORTAL,
                          "HUMAN_TIMEOUT_SECONDS": {"captcha": 30, "otp": 30}}


@pytest.fixture
def staff(db):
    return get_user_model().objects.create_user("staff", password="pw-for-tests", is_staff=True)


@pytest.fixture
def api(staff):
    c = APIClient()
    c.force_authenticate(staff)
    return c


def customer(pan="ABCDE1234F", name="Aarav Sharma", password=PASSWORD):
    return services.add_customer(pan=pan, name=name, password=password, consent_note="test consent")


# ------------------------------------------------------------------ services

@pytest.mark.django_db
def test_customer_needs_consent_and_password_is_encrypted(settings):
    settings.TAX_FETCH = {**settings.TAX_FETCH, "REQUIRE_CONSENT": True}   # a real deployment
    with pytest.raises(services.ServiceError, match="consent"):
        services.add_customer(pan="ABCDE1234F", name="A", password=PASSWORD, consent_note=" ")
    c = customer()
    assert PASSWORD not in c.password_encrypted and c.portal_password() == PASSWORD and c.has_consent
    assert [a.action for a in AuditEvent.objects.order_by("id")] == ["customer_added", "consent_given"]


@pytest.mark.django_db
def test_run_rules():
    c = customer()
    services.request_run(c, "ais")
    with pytest.raises(services.ServiceError) as e:
        services.request_run(c, "filed_returns")
    assert e.value.code == "run_active"
    FetchRun.objects.update(status="done")
    services.block_login(c, "wrong_password: Invalid password")
    with pytest.raises(services.ServiceError) as e:
        services.request_run(c, "ais")
    assert e.value.code == "login_blocked"
    services.update_password(c, "new-pass")           # someone fixed it: allowed again
    services.request_run(c, "ais")


@pytest.mark.django_db
def test_queue_order_and_claim():
    a, b = customer(), customer("BCDPM5678L", "Priya Menon")
    r1, r2 = services.request_run(a, "ais"), services.request_run(b, "ais")
    assert services.claim_next_run("w").pk == r1.pk
    assert services.claim_next_run("w").pk == r2.pk
    assert services.claim_next_run("w") is None
    assert services.recover_abandoned_runs("w") == 2
    assert set(FetchRun.objects.values_list("error_code", flat=True)) == {"worker_restarted"}


@pytest.mark.django_db
def test_withdraw_consent_deletes_files_and_cancels_queued(settings):
    c = customer()
    folder = settings.TAX_FETCH["MEDIA_DIR"] / c.pan / "FY2025-26"
    folder.mkdir(parents=True)
    (folder / "AIS_x.json").write_text("{}")
    FetchedFile.objects.create(customer=c, kind="ais", period="FY2025-26", path=f"tax_fetch/{c.pan}/FY2025-26/AIS_x.json",
                               size=2, sha256="0" * 64)
    run = services.request_run(c, "ais")
    assert services.withdraw_consent(c) == 1
    assert not folder.exists() and not FetchedFile.objects.exists()
    run.refresh_from_db()
    assert run.status == "stopped" and run.error_code == "consent_withdrawn"
    with pytest.raises(services.ServiceError, match="consent"):
        services.request_run(c, "ais")


@pytest.mark.django_db
def test_audit_is_append_only():
    ev = services.audit(AuditEvent.Action.RUN_REQUESTED)
    ev.detail = {"tampered": True}
    with pytest.raises(ValueError):
        ev.save()


@pytest.mark.django_db
def test_human_answer_is_wiped_after_use_and_requests_expire():
    run = services.request_run(customer(), "ais")
    hr = services.open_human_request(run, "otp", "Enter OTP")
    assert services.take_human_answer(hr.pk) is None
    services.answer_human_request(hr.pk, "123456")
    assert services.take_human_answer(hr.pk) == "123456"
    hr.refresh_from_db()
    assert hr.answer == "" and hr.status == "used"
    old = services.open_human_request(run, "captcha", "Type it")
    HumanRequest.objects.filter(pk=old.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
    with pytest.raises(services.ServiceError) as e:
        services.take_human_answer(old.pk)
    assert e.value.code == "human_timeout"


# ----------------------------------------------------------------------- API

@pytest.mark.django_db
def test_api_requires_login():
    for url in ("/api/tax-fetch/customers/", "/api/tax-fetch/runs/", "/api/tax-fetch/audit/"):
        assert APIClient().get(url).status_code in (401, 403)


@pytest.mark.django_db
def test_api_customer_and_run_flow(api):
    r = api.post("/api/tax-fetch/customers/", {"pan": "abcde1234f", "name": "Aarav", "password": PASSWORD,
                                               "consent_note": "signed form"}, format="json")
    assert r.status_code == 201 and r.data["pan"] == "ABCDE1234F" and "password" not in r.data
    cid = r.data["id"]
    r = api.post("/api/tax-fetch/runs/", {"customer": cid, "kind": "ais", "fy": "2025-26"}, format="json")
    assert r.status_code == 201 and r.data["status"] == "queued" and r.data["requested_by"] == "staff"
    assert api.post("/api/tax-fetch/runs/", {"customer": cid, "kind": "ais"}, format="json").status_code == 409
    detail = api.get(f"/api/tax-fetch/runs/{r.data['id']}/").data
    assert detail["steps"] == [] and detail["waiting_for"] is None
    assert api.get("/api/tax-fetch/customers/").data[0]["active_run"] == r.data["id"]
    audit = api.get("/api/tax-fetch/audit/").data
    assert {"customer_added", "run_requested"} <= {a["action"] for a in audit}
    assert next(a for a in audit if a["action"] == "run_requested")["actor_label"] == "staff"


@pytest.mark.django_db
def test_api_file_download_is_logged_and_confined(api, settings):
    c = customer()
    folder = settings.MEDIA_ROOT / "tax_fetch" / c.pan / "FY2025-26"
    folder.mkdir(parents=True)
    (folder / "AIS_x.json").write_text('{"pan": "ABCDE1234F"}')
    good = FetchedFile.objects.create(customer=c, kind="ais", period="FY2025-26", size=22, sha256="a" * 64,
                                      path=f"tax_fetch/{c.pan}/FY2025-26/AIS_x.json")
    r = api.get(f"/api/tax-fetch/files/{good.pk}/download/")
    assert r.status_code == 200 and b"ABCDE1234F" in b"".join(r.streaming_content)
    assert AuditEvent.objects.filter(action="file_opened", file=good, actor_label="staff").exists()
    evil = FetchedFile.objects.create(customer=c, kind="ais", period="x", size=1, sha256="b" * 64,
                                      path="../../../etc/hosts")
    assert api.get(f"/api/tax-fetch/files/{evil.pk}/download/").status_code == 404


# --------------------------------------------------------------- the worker

def run_worker_once(navigator=None, **overrides):
    overrides.setdefault("ais_docs", ("json",))   # the AIS PDF has its own tests
    ex = RunExecutor(navigator_factory=lambda: navigator, config_overrides=overrides, human_poll_seconds=0.3)
    try:
        return ex.claim_and_execute("test-worker")
    finally:
        ex.shutdown()


@pytest.fixture
def pace():
    yield
    time.sleep(2)  # stay under the portal's rate limit


@needs_portal
@pytest.mark.django_db(transaction=True)
def test_worker_ais_run(pace):
    c = customer()
    run = services.request_run(c, "ais", fy="2024-25")
    run_worker_once()
    run.refresh_from_db()
    assert run.status == "done" and run.stage == "done" and run.seconds
    f = FetchedFile.objects.get(customer=c)
    assert f.kind == "ais" and f.period == "FY2024-25" and os.path.exists(f.absolute_path)
    assert run.summary["years"] == ["2024-25"] and run.summary["files"] == 1 and run.summary["failed"] == []
    steps = list(run.steps.values_list("step", flat=True))
    assert steps[0] == "start" and "captcha" in steps and "check" in steps
    c.refresh_from_db()
    assert c.last_fetched_at is not None


@needs_portal
@pytest.mark.django_db(transaction=True)
def test_worker_ais_run_records_json_and_pdf(pace):
    c = customer()
    run = services.request_run(c, "ais", fy="2024-25")
    run_worker_once(ais_docs=("json", "pdf"))
    run.refresh_from_db()
    assert run.status == "done", run.error_message
    files = {f.kind: f for f in FetchedFile.objects.filter(customer=c)}
    assert sorted(files) == ["ais", "ais_pdf"]
    assert files["ais_pdf"].period == "FY2024-25" and files["ais_pdf"].path.endswith(".pdf")
    assert os.path.exists(files["ais_pdf"].absolute_path)
    assert run.summary["years"] == ["2024-25"] and run.summary["files"] == 2 and run.summary["failed"] == []


@needs_portal
@pytest.mark.django_db(transaction=True)
def test_worker_ais_all_years(pace):
    c = customer()
    run = services.request_run(c, "ais")                     # no year: every year the portal has
    assert run.params == {"fy": None}
    run_worker_once()
    run.refresh_from_db()
    assert run.status == "done", run.error_message
    assert run.summary["years"] == ["2025-26", "2024-25", "2023-24"] and run.summary["files"] == 3
    assert sorted(FetchedFile.objects.filter(customer=c).values_list("period", flat=True)) == \
        ["FY2023-24", "FY2024-25", "FY2025-26"]
    assert run.error_message == ""


@needs_portal
@pytest.mark.django_db(transaction=True)
def test_worker_both_fetches_ais_and_returns_in_one_login(pace):
    c = customer("ABCDE1234F", "Aarav Sharma")
    run = services.request_run(c, "both", fy="2024-25")
    assert run.params == {"fy": "2024-25", "years": 0}
    run_worker_once()
    run.refresh_from_db()
    assert run.status == "done", run.error_message
    # One login step, then both an AIS file and filed-return files, all under this one run.
    assert run.steps.filter(step="login", status="done").count() == 1
    kinds = set(FetchedFile.objects.filter(customer=c, run=run).values_list("kind", flat=True))
    assert "ais" in kinds and ("itr_receipt" in kinds or "itr_json" in kinds)
    # The summary carries the per-section detail and combined totals.
    assert run.summary["ais"]["years"] == ["2024-25"]
    assert run.summary["filed_returns"]["years"]
    assert run.summary["files"] == run.summary["ais"]["files"] + run.summary["filed_returns"]["files"]


@needs_portal
@pytest.mark.django_db(transaction=True)
def test_worker_filed_returns_all_by_default(pace):
    c = customer("CDEPK9012M", "Rohan Kapoor")
    run = services.request_run(c, "filed_returns")             # no count: the newest 3 years (2 here)
    assert run.params == {"years": 0}
    run_worker_once()
    run.refresh_from_db()
    assert run.status == "done", run.error_message
    returns = FiledReturn.objects.filter(customer=c).count()
    assert returns == 2 and len(run.summary["years"]) == returns
    # Default: receipt and JSON from the portal, the ITR PDF built from the JSON.
    assert FetchedFile.objects.filter(customer=c).count() == 3 * returns
    assert set(FetchedFile.objects.filter(customer=c).values_list("kind", flat=True)) == \
        {"itr_receipt", "itr_json", "itr_form_json"}
    assert all(f.filed_return_id for f in FetchedFile.objects.filter(customer=c))   # linked to its return


@needs_portal
@pytest.mark.django_db(transaction=True)
def test_worker_filed_returns_twice(pace):
    c = customer("EFGPR7890P", "Vikram Reddy")
    services.request_run(c, "filed_returns", years=2)
    run_worker_once()
    assert FiledReturn.objects.filter(customer=c).count() == 3          # all cards recorded
    assert FetchedFile.objects.filter(customer=c).count() == 6           # 2 years x form, receipt, JSON
    first = {f.path: f.downloaded_at for f in FetchedFile.objects.all()}
    assert all(f.filed_return_id for f in FetchedFile.objects.all())
    time.sleep(2)

    run2 = services.request_run(c, "filed_returns", years=2)
    run_worker_once()
    run2.refresh_from_db()
    s2 = {k: v for k, v in run2.summary.items() if k != "nav"}   # nav = navigation telemetry
    assert s2 == {"years": run2.summary["years"], "files": 6, "new": 0, "unchanged": 6}
    assert run2.summary["nav"]["deterministic"] is True and run2.summary["nav"]["llm_calls"] == 0
    assert {f.path: f.downloaded_at for f in FetchedFile.objects.all()} == first   # nothing new stored
    assert all(f.last_confirmed_at > f.downloaded_at for f in FetchedFile.objects.all())
    assert AuditEvent.objects.filter(run=run2, action="file_unchanged").count() == 6
    # the second run reused the saved files instead of downloading them again
    assert not RunStep.objects.filter(run=run2, step="download").exists()


@needs_portal
@pytest.mark.django_db(transaction=True)
def test_worker_wrong_password_blocks_customer(pace):
    c = customer("FGHPJ2345Q", "Meera Joshi", password="wrong-password")
    run = services.request_run(c, "ais")
    run_worker_once()
    run.refresh_from_db()
    c.refresh_from_db()
    assert run.status == "stopped" and run.error_code == "wrong_password" and run.screenshot_path
    assert c.login_blocked
    with pytest.raises(services.ServiceError, match="blocked"):
        services.request_run(c, "ais")
    # Reset the portal's wrong-password counter so other tests do not find the account locked.
    from payroll.features.tax_fetch import AgentConfig, Credentials, TaxPortalAgent
    with TaxPortalAgent(AgentConfig(portal_url=PORTAL)) as agent:
        agent.login(Credentials("FGHPJ2345Q", PASSWORD))


@needs_portal
@pytest.mark.django_db(transaction=True)
def test_worker_needs_you_captcha(pace):
    """Human CAPTCHA mode: the run waits in 'Needs you' until a person answers via the inbox."""
    c = customer("CDEPK9012M", "Rohan Kapoor")     # also exercises the OTP step (test OTP)
    run = services.request_run(c, "ais", fy="2025-26")   # one year: one CAPTCHA to answer
    seen = {}

    def person():
        from django.db import connections
        try:
            deadline = time.time() + 60
            while time.time() < deadline:
                hr = HumanRequest.objects.filter(run=run, status="waiting").first()
                if hr:
                    seen["image"] = bytes(hr.image)[:4]
                    seen["run_status"] = FetchRun.objects.get(pk=run.pk).status
                    services.answer_human_request(hr.pk, "TEST01")   # mock portal accepts the test answer
                    return
                time.sleep(0.3)
        finally:
            connections.close_all()

    t = threading.Thread(target=person)
    t.start()
    run_worker_once(captcha_mode="human")
    t.join()
    run.refresh_from_db()
    assert seen == {"image": b"\x89PNG", "run_status": "needs_you"}
    assert run.status == "done"
    assert HumanRequest.objects.get(run=run).answer == ""     # wiped after use


@needs_portal
@pytest.mark.django_db(transaction=True)
def test_worker_popup_with_llm(pace):
    c = customer("BCDPM5678L", "Priya Menon")
    run = services.request_run(c, "ais")
    run_worker_once(navigator=RuleNavigator(), navigation="llm")   # opt in to LLM navigation
    run.refresh_from_db()
    assert run.status == "done" and run.llm_calls == 2  # dismiss the popup, then choose AIS
    assert run.steps.filter(step="llm").count() == 2


# ------------------------------------------------------- phase 7 API additions

@pytest.mark.django_db
def test_session_login_logout(staff):
    c = APIClient(enforce_csrf_checks=True)
    r = c.get("/api/auth/session/")
    assert r.data == {"user": None} and "csrftoken" in r.cookies
    token = r.cookies["csrftoken"].value
    assert c.post("/api/auth/login/", {"username": "staff", "password": "nope"}, format="json",
                  HTTP_X_CSRFTOKEN=token).status_code == 400
    # without the CSRF header the login is refused
    assert c.post("/api/auth/login/", {"username": "staff", "password": "pw-for-tests"},
                  format="json").status_code == 403
    r = c.post("/api/auth/login/", {"username": "staff", "password": "pw-for-tests"}, format="json",
               HTTP_X_CSRFTOKEN=token)
    assert r.status_code == 200 and r.data["user"]["username"] == "staff"
    token = c.cookies["csrftoken"].value  # rotated on login
    assert c.get("/api/tax-fetch/customers/").status_code == 200
    assert c.post("/api/auth/logout/", HTTP_X_CSRFTOKEN=token).status_code == 200
    assert c.get("/api/tax-fetch/customers/").status_code == 403


@pytest.mark.django_db
def test_file_content_is_logged_and_json_only(api, settings):
    c = customer()
    folder = settings.MEDIA_ROOT / "tax_fetch" / c.pan / "FY2025-26"
    folder.mkdir(parents=True)
    (folder / "AIS_x.json").write_text('{"pan": "ABCDE1234F", "totals": {"tds": 5}}')
    (folder / "x.pdf").write_bytes(b"%PDF-")
    j = FetchedFile.objects.create(customer=c, kind="ais", period="FY2025-26", size=1, sha256="a" * 64,
                                   path=f"tax_fetch/{c.pan}/FY2025-26/AIS_x.json")
    p = FetchedFile.objects.create(customer=c, kind="itr_form", period="AY2026-27", size=1, sha256="b" * 64,
                                   path=f"tax_fetch/{c.pan}/FY2025-26/x.pdf")
    r = api.get(f"/api/tax-fetch/files/{j.pk}/content/")
    assert r.status_code == 200 and r.data["data"]["totals"]["tds"] == 5
    assert AuditEvent.objects.filter(action="file_opened", file=j, detail__view="screen").exists()
    assert api.get(f"/api/tax-fetch/files/{p.pk}/content/").status_code == 400


# ------------------------------------------------------------ phase 8: gaps

@pytest.mark.django_db
def test_api_account_actions(api, settings):
    c = customer()
    services.block_login(c, "wrong_password: Invalid password")
    assert api.post(f"/api/tax-fetch/customers/{c.pk}/password/", {"password": "new"}, format="json").status_code == 200
    c.refresh_from_db()
    assert not c.login_blocked and c.portal_password() == "new"

    folder = settings.MEDIA_ROOT / "tax_fetch" / c.pan
    folder.mkdir(parents=True)
    (folder / "f.json").write_text("{}")
    FetchedFile.objects.create(customer=c, kind="ais", period="FY2025-26", size=2, sha256="c" * 64,
                               path=f"tax_fetch/{c.pan}/f.json")
    r = api.post(f"/api/tax-fetch/customers/{c.pk}/withdraw-consent/")
    assert r.status_code == 200 and r.data["files_deleted"] == 1 and not folder.exists()
    assert api.post("/api/tax-fetch/runs/", {"customer": c.pk, "kind": "ais"}, format="json").data["code"] == "no_consent"

    assert api.delete(f"/api/tax-fetch/customers/{c.pk}/").status_code == 204
    assert not TaxCustomer.objects.filter(pk=c.pk).exists()
    # the audit trail survives the customer
    assert set(AuditEvent.objects.filter(pan="ABCDE1234F").values_list("action", flat=True)) >= {
        "password_updated", "consent_withdrawn", "files_deleted", "customer_deleted"}


@pytest.mark.django_db
def test_api_needs_you(api):
    run = services.request_run(customer(), "ais")
    hr = services.open_human_request(run, "captcha", "Type it", image=b"\x89PNG fake")
    listed = api.get("/api/tax-fetch/needs-you/").data
    assert [x["id"] for x in listed] == [hr.pk] and listed[0]["pan"] == "ABCDE1234F"
    img = api.get(listed[0]["image_url"])
    assert img.status_code == 200 and img["Content-Type"] == "image/png"
    assert api.post(f"/api/tax-fetch/needs-you/{hr.pk}/answer/", {"answer": " "}, format="json").status_code == 400
    assert api.post(f"/api/tax-fetch/needs-you/{hr.pk}/answer/", {"answer": "AB12CD"}, format="json").status_code == 200
    assert api.post(f"/api/tax-fetch/needs-you/{hr.pk}/answer/", {"answer": "again"}, format="json").status_code == 409
    assert api.get("/api/tax-fetch/needs-you/").data == []
    assert api.get(f"/api/tax-fetch/needs-you/{hr.pk}/image/").status_code == 404   # closed: image gone


@pytest.mark.django_db
def test_api_run_screenshot(api, settings):
    run = services.request_run(customer(), "ais")
    assert api.get(f"/api/tax-fetch/runs/{run.pk}/screenshot/").status_code == 404
    shot = settings.MEDIA_ROOT / "tax_fetch" / "_screens" / "x.png"
    shot.parent.mkdir(parents=True)
    shot.write_bytes(b"\x89PNG")
    FetchRun.objects.filter(pk=run.pk).update(screenshot_path="tax_fetch/_screens/x.png")
    r = api.get(f"/api/tax-fetch/runs/{run.pk}/")
    assert r.data["screenshot_url"] and api.get(r.data["screenshot_url"]).status_code == 200


@needs_portal
@pytest.mark.django_db(transaction=True)
def test_worker_command_drains_queue(pace, settings, monkeypatch):
    from io import StringIO
    from django.core.management import call_command
    # backend/.env may say TAX_FETCH_WORKER=docker (only the container may take runs); this
    # test runs the command here on purpose.
    monkeypatch.delenv("TAX_FETCH_WORKER", raising=False)
    # The command takes its LLM and route settings from backend/.env. A developer's .env may say
    # TAX_FETCH_LLM=relay, which waits 10 minutes per move for an answer nobody gives here: pin
    # the fixed route with no LLM (this test is about draining the queue, not about the route).
    settings.TAX_FETCH = {**settings.TAX_FETCH, "NAVIGATION": "fixed", "LLM": "none"}
    monkeypatch.setenv("TAX_FETCH_AIS_DOCS", "json")
    a, b = customer(), customer("EFGPR7890P", "Vikram Reddy")
    services.request_run(a, "ais")
    services.request_run(b, "ais", fy="2023-24")
    out = StringIO()
    call_command("run_tax_fetch", "--drain", "--name", "test-cmd", stdout=out)
    assert list(FetchRun.objects.order_by("id").values_list("status", flat=True)) == ["done", "done"]
    assert "run" in out.getvalue() and "done" in out.getvalue()


# ------------------------------------------------- portal website per customer

PORTAL2 = os.environ.get("TAX_PORTAL2_URL", "http://localhost:8310")
def _up(url):
    import urllib.request
    try:
        urllib.request.urlopen(url + "/login", timeout=2)
        return True
    except OSError:
        return False


needs_portal2 = pytest.mark.skipif(not _up(PORTAL2), reason=f"second mock portal not running at {PORTAL2}")


@pytest.mark.django_db
def test_same_pan_on_two_portals_and_bad_urls():
    a = customer()                                                     # the local portal
    b = services.add_customer(pan="ABCDE1234F", name="Aarav (site 2)", password=PASSWORD,
                              consent_note="test", portal_url="HTTPS://Demo-2.Example.com/")
    assert b.portal_url == "https://demo-2.example.com" and a.portal_url == PORTAL
    assert a.files_dir != b.files_dir and "portals/demo-2.example.com" in str(b.files_dir)
    with pytest.raises(services.ServiceError) as e:
        services.add_customer(pan="abcde1234f", name="x", password="p", consent_note="t",
                              portal_url="https://demo-2.example.com")
    assert e.value.code == "duplicate_pan"
    for bad in ("ftp://x.example.com", "not a url", "javascript:alert(1)", "https://"):
        with pytest.raises(services.ServiceError) as e:
            services.add_customer(pan="ZZZPZ9999Z", name="x", password="p", consent_note="t", portal_url=bad)
        assert e.value.code == "bad_portal_url"


@pytest.mark.django_db
def test_change_portal_is_audited_and_clears_block(api):
    c = customer()
    services.block_login(c, "wrong_password: Invalid password")
    r = api.post(f"/api/tax-fetch/customers/{c.pk}/portal/", {"portal_url": "https://site-3.example.com/"}, format="json")
    assert r.status_code == 200 and r.data["portal_url"] == "https://site-3.example.com" and not r.data["login_blocked"]
    ev = AuditEvent.objects.filter(action="portal_changed").get()
    assert ev.detail == {"old": PORTAL, "new": "https://site-3.example.com"}
    run = services.request_run(TaxCustomer.objects.get(pk=c.pk), "ais")
    assert run.portal_url == "https://site-3.example.com"
    assert api.get("/api/tax-fetch/customers/portals/").data["portals"][0] == PORTAL


@pytest.mark.django_db
def test_api_add_customer_with_portal(api):
    r = api.post("/api/tax-fetch/customers/", {"pan": "ABCDE1234F", "name": "A", "password": PASSWORD,
                                               "consent_note": "form", "portal_url": "https://x.example.com"},
                 format="json")
    assert r.status_code == 201 and r.data["portal_url"] == "https://x.example.com" and not r.data["is_default_portal"]
    bad = api.post("/api/tax-fetch/customers/", {"pan": "ABCDE1234F", "name": "A", "password": PASSWORD,
                                                 "consent_note": "form", "portal_url": "x.example.com"}, format="json")
    assert bad.status_code == 400 and bad.data["code"] == "bad_portal_url"


@needs_portal
@pytest.mark.django_db(transaction=True)
def test_worker_unreachable_portal(pace):
    c = services.add_customer(pan="ABCDE1234F", name="A", password=PASSWORD, consent_note="t",
                              portal_url="http://localhost:1")            # nothing listens here
    run = services.request_run(c, "ais")
    run_worker_once()
    run.refresh_from_db()
    assert run.status == "stopped" and run.error_code == "portal_unreachable"


@needs_portal2
@pytest.mark.django_db(transaction=True)
def test_worker_runs_on_the_customers_portal(pace, settings):
    local, other = customer(), services.add_customer(pan="ABCDE1234F", name="A2", password=PASSWORD,
                                                     consent_note="t", portal_url=PORTAL2)
    services.request_run(other, "ais", fy="2024-25")
    run_worker_once()
    f = FetchedFile.objects.get()
    assert f.customer == other and f.path.startswith("tax_fetch/portals/localhost-8310/ABCDE1234F/FY2024-25/")
    assert not (settings.TAX_FETCH["MEDIA_DIR"] / "ABCDE1234F").exists()     # nothing in the local portal's folder
    run = FetchRun.objects.get()
    assert run.portal_url == PORTAL2 and run.steps.filter(detail__contains="localhost:8310").exists()



# --------------------------------------- name from the portal; consent optional

@pytest.mark.django_db
def test_mock_setup_needs_only_website_pan_password(api):
    r = api.post("/api/tax-fetch/customers/", {"pan": "ABCDE1234F", "password": PASSWORD,
                                               "portal_url": "https://x.example.com"}, format="json")
    assert r.status_code == 201 and r.data["name"] == "" and r.data["has_consent"]
    assert r.data["consent_note"] == services.NO_CONSENT_NEEDED
    assert api.get("/api/tax-fetch/customers/portals/").data["require_consent"] is False


@pytest.mark.django_db
def test_real_deployment_still_requires_consent(api, settings):
    settings.TAX_FETCH = {**settings.TAX_FETCH, "REQUIRE_CONSENT": True}
    r = api.post("/api/tax-fetch/customers/", {"pan": "ABCDE1234F", "password": PASSWORD}, format="json")
    assert r.status_code == 400 and r.data["code"] == "consent_required"
    assert api.get("/api/tax-fetch/customers/portals/").data["require_consent"] is True


@needs_portal
@pytest.mark.django_db(transaction=True)
def test_worker_reads_name_from_portal(pace):
    c = services.add_customer(pan="EFGPR7890P", password=PASSWORD)          # no name given
    run = services.request_run(c, "ais")
    run_worker_once()
    c.refresh_from_db()
    run.refresh_from_db()
    assert run.status == "done" and c.name == "Vikram Reddy"
    ev = AuditEvent.objects.get(action="name_from_portal")
    assert ev.detail == {"old": "", "new": "Vikram Reddy"}
