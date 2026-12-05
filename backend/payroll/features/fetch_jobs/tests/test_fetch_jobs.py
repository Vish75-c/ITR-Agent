"""fetch_jobs: the three services, job status, downloads, the password wipe, retention."""

from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from payroll.features.api_access.models import ApiClient
from payroll.features.fetch_jobs.gateway import TaxFetchGateway
from payroll.features.fetch_jobs.models import FetchJob
from payroll.features.fetch_jobs.purge import PurgeExpiredFiles
from payroll.features.fetch_jobs.signals import job_finished
from payroll.features.tax_fetch import services as engine
from payroll.features.tax_fetch.models import AuditEvent, FetchedFile, FetchRun, TaxCustomer

from .helpers import AIS_PDF, BODY, PAN, finish, http, make_client, submit

MOCK = "http://localhost:8300"


@pytest.fixture(autouse=True)
def env(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    settings.TAX_FETCH = {**settings.TAX_FETCH, "MEDIA_DIR": tmp_path / "tax_fetch", "PORTAL_URL": MOCK}
    settings.PUBLIC_API = {**settings.PUBLIC_API, "PORTAL_URL": MOCK, "BASE_URL": "",
                           "FILE_RETENTION_SECONDS": 3 * 3600}
    cache.clear()


@pytest.fixture
def heard():
    events = []

    def receiver(sender, job, payload, **kw):
        events.append(payload)

    job_finished.connect(receiver)
    yield events
    job_finished.disconnect(receiver)


def job_of(r):
    return FetchJob.objects.get(pk=r.json()["job_id"])


# ------------------------------------------------------------------- submit

@pytest.mark.django_db
@pytest.mark.parametrize("service,extra,kind,params", [
    ("ais", {"fy": "2025-26"}, "ais", {"fy": "2025-26"}),
    ("ais", {}, "ais", {"fy": None}),
    ("filed-returns", {"years": 2}, "filed_returns", {"years": 2}),
    ("ais-and-filed-returns", {"fy": "2024-25", "years": 5}, "both", {"fy": "2024-25", "years": 5}),
])
def test_each_service_queues_the_right_run(service, extra, kind, params):
    client, raw = make_client()
    r = submit(raw, service, extra)
    assert r.status_code == 202, r.content
    body = r.json()
    assert body["status"] == "queued" and body["reference_id"] == "loan-1" and body["pan"] == PAN
    assert body["links"]["self"] == f"/api/v1/jobs/{body['job_id']}" and "password" not in r.content.decode()
    run = FetchRun.objects.get()
    assert (run.kind, run.params) == (kind, params) and run.status == "queued"
    customer = run.customer
    assert customer.workspace == client.workspace and customer.portal_url == MOCK
    assert customer.portal_password() == "Secret@123" and customer.consent_note == "API consent ref: CNS-1"
    assert set(AuditEvent.objects.values_list("actor_label", flat=True)) == {"api:quickloan"}


@pytest.mark.django_db
@pytest.mark.parametrize("body,field", [({"pan": "nope"}, "pan"), ({"consent_ref": ""}, "consent_ref"),
                                        ({"fy": "2025-27"}, "fy"), ({"years": 0}, "years"),
                                        ({"password": ""}, "password")])
def test_invalid_bodies_are_rejected(body, field):
    _, raw = make_client()
    r = submit(raw, "ais-and-filed-returns", body)
    assert r.status_code == 400 and r.json()["code"] == "invalid_request" and field in r.json()["fields"]
    assert not FetchRun.objects.exists() and not TaxCustomer.objects.exists()


@pytest.mark.django_db
def test_one_active_job_per_pan_and_the_password_is_not_overwritten():
    _, raw = make_client()
    assert submit(raw).status_code == 202
    r = submit(raw, "filed-returns", {"password": "Other@999"})
    assert r.status_code == 409 and r.json()["code"] == "job_in_progress"
    assert TaxCustomer.objects.get().portal_password() == "Secret@123"
    assert FetchJob.objects.count() == 1 and FetchRun.objects.count() == 1


@pytest.mark.django_db
def test_idempotency_key_replays_and_rejects_reuse():
    _, raw = make_client()
    first = submit(raw, key="k-1")
    again = submit(raw, key="k-1")
    assert (first.status_code, again.status_code) == (202, 200)
    assert again.json()["job_id"] == first.json()["job_id"] and FetchRun.objects.count() == 1
    r = submit(raw, body={"pan": "BCDPM5678L"}, key="k-1")
    assert r.status_code == 409 and r.json()["code"] == "idempotency_conflict"
    assert submit(raw, key="x" * 101).json()["code"] == "invalid_request"


@pytest.mark.django_db
def test_daily_quota():
    _, raw = make_client(daily_quota=2)
    assert submit(raw, body={"pan": "AAAAA1111A"}).status_code == 202
    assert submit(raw, body={"pan": "BBBBB2222B"}).status_code == 202
    r = submit(raw, body={"pan": "CCCCC3333C"})
    assert r.status_code == 429 and r.json()["code"] == "daily_quota_exceeded" and int(r["Retry-After"]) > 0


@pytest.mark.django_db
def test_clients_are_isolated_from_each_other_and_from_staff():
    a, raw_a = make_client("alpha")
    b, raw_b = make_client("beta")
    engine.add_customer(pan=PAN, password="staff-pw", consent_note="staff")      # the staff app's own copy
    job_a = job_of(submit(raw_a))
    job_b = job_of(submit(raw_b, body={"password": "B-pass"}))                    # same PAN, other client
    ca, cb = (FetchRun.objects.get(pk=j.run_id).customer for j in (job_a, job_b))
    assert ca.pk != cb.pk and ca.files_dir != cb.files_dir
    assert (ca.portal_password(), cb.portal_password()) == ("Secret@123", "B-pass")
    assert TaxCustomer.objects.get(workspace="").portal_password() == "staff-pw"   # untouched
    finish(job_a.run_id)
    file_id = FetchedFile.objects.get(customer=ca).pk
    assert http(raw_b).get(f"/api/v1/jobs/{job_a.id}").json()["code"] == "job_not_found"
    assert http(raw_b).get(f"/api/v1/jobs/{job_b.id}/files/{file_id}").json()["code"] == "file_not_found"


# ------------------------------------------------------------ status, files

@pytest.mark.django_db
def test_job_lifecycle_from_queued_to_downloaded(heard):
    _, raw = make_client()
    job = job_of(submit(raw, "ais-and-filed-returns"))
    get = lambda: http(raw).get(f"/api/v1/jobs/{job.id}").json()
    assert (get()["status"], get()["result"]) == ("queued", None)

    engine.claim_next_run("w")
    assert get()["status"] == "processing" and get()["stage"] == "logging_in"

    summary = {"ais": {"years": ["2025-26"], "failed": ["FY 2024-25: ais_queued"]},
               "filed_returns": {"years": ["2025-26"], "failed": []}}
    receipt = ("itr_receipt", "AY2025-26", "ITR-V_123.pdf", b"%PDF-1.4 receipt")
    finish(job.run_id, files=(AIS_PDF, receipt), summary=summary,
           returns=[{"assessment_year": "2025-26", "itr_form": "ITR-1", "ack_no": "123"}])
    body = get()
    assert body["status"] == "completed" and body["error"] is None
    assert body["result"] == {"ais": {"years_fetched": ["2025-26"], "not_fetched": ["FY 2024-25: ais_queued"]},
                              "filed_returns": {"returns": [{"assessment_year": "2025-26", "itr_form": "ITR-1",
                                                             "ack_no": "123", "filing_date": None, "filing_type": "",
                                                             "status": ""}], "not_fetched": []}}
    assert [f["kind"] for f in body["files"]] == ["ais_pdf", "itr_receipt"]
    assert body["files_expire_at"] and body["files_deleted"] is False
    assert heard == [body]                                    # the webhook payload is the GET body

    r = http(raw).get(body["files"][0]["download_url"])
    assert r.status_code == 200 and b"".join(r.streaming_content) == AIS_PDF[3]
    assert r["Cache-Control"] == "no-store"
    opened = AuditEvent.objects.get(action="file_opened")
    assert opened.actor_label == "api:quickloan" and opened.detail == {"via": "api"}


@pytest.mark.django_db
def test_password_is_wiped_when_the_job_ends():
    _, raw = make_client()
    job = job_of(submit(raw))
    finish(job.run_id)
    customer = TaxCustomer.objects.get(workspace__startswith="api-")
    assert customer.password_encrypted == ""
    job.refresh_from_db()
    assert job.finished_at and job.files_expire_at == job.finished_at + timedelta(hours=3)
    assert job.password_fingerprint == ""


@pytest.mark.django_db
def test_wipe_skips_a_password_a_newer_job_is_using():
    """R6: the old run is saved as done, a new job stores a new password, then the old run's
    finish event arrives. The new password must survive."""
    _, raw = make_client()
    old = job_of(submit(raw))
    FetchRun.objects.filter(pk=old.run_id).update(status="done", finished_at=timezone.now())
    new = job_of(submit(raw, body={"password": "Newer@1"}))
    finish(old.run_id)                                    # its finish event, late
    assert TaxCustomer.objects.get(workspace__startswith="api-").portal_password() == "Newer@1"
    finish(new.run_id)
    assert TaxCustomer.objects.get(workspace__startswith="api-").password_encrypted == ""


@pytest.mark.django_db
def test_a_rejected_password_is_never_sent_again():
    _, raw = make_client()
    job = job_of(submit(raw))
    finish(job.run_id, status="stopped", error_code="wrong_password", error_message="The portal rejected the password.",
           files=())
    body = http(raw).get(f"/api/v1/jobs/{job.id}").json()
    assert body["status"] == "failed" and body["error"]["code"] == "wrong_password"

    r = submit(raw)
    assert r.status_code == 422 and r.json()["code"] == "wrong_password_reused"
    assert FetchRun.objects.count() == 1                    # nothing was queued
    second = job_of(submit(raw, body={"password": "Right@1"}))
    assert TaxCustomer.objects.get(workspace__startswith="api-").login_blocked is False
    finish(second.run_id)
    assert submit(raw).status_code == 202                   # the last job succeeded: no more memory


@pytest.mark.django_db
def test_internal_errors_do_not_leak_details():
    _, raw = make_client()
    job = job_of(submit(raw))
    finish(job.run_id, status="failed", error_code="internal_error", error_message="KeyError: 'x' at agent.py:12",
           files=())
    error = http(raw).get(f"/api/v1/jobs/{job.id}").json()["error"]
    assert error == {"code": "internal_error", "message": "The fetch failed on our side. Submit the job again."}


@pytest.mark.django_db
def test_a_removed_run_reads_as_unavailable():
    _, raw = make_client()
    job = job_of(submit(raw))
    TaxCustomer.objects.filter(workspace__startswith="api-").delete()
    body = http(raw).get(f"/api/v1/jobs/{job.id}").json()
    assert body["status"] == "failed" and body["error"]["code"] == "job_unavailable"


# ----------------------------------------------------------------- retention

def files_on_disk(tmp_path):
    return sorted(p.name for p in (tmp_path / "tax_fetch").rglob("*") if p.is_file())


@pytest.mark.django_db
def test_files_are_purged_three_hours_after_the_job(tmp_path):
    _, raw = make_client()
    job = job_of(submit(raw))
    t0 = timezone.now()
    finish(job.run_id, at=t0)
    purge = lambda at: PurgeExpiredFiles(TaxFetchGateway(), clock=lambda: at).run_once()
    assert purge(t0 + timedelta(hours=2, minutes=59)) == 0 and files_on_disk(tmp_path) == [AIS_PDF[2]]
    assert purge(t0 + timedelta(hours=3, seconds=1)) == 1 and files_on_disk(tmp_path) == []
    assert purge(t0 + timedelta(hours=4)) == 0                         # idempotent

    body = http(raw).get(f"/api/v1/jobs/{job.id}").json()
    assert body["files"] == [] and body["files_deleted"] is True and body["status"] == "completed"
    assert http(raw).get(f"/api/v1/jobs/{job.id}/files/1").json()["code"] == "files_expired"
    assert AuditEvent.objects.filter(action="files_deleted", actor_label="api:retention").count() == 1


@pytest.mark.django_db
def test_purge_waits_for_the_latest_job_and_skips_an_active_one(tmp_path):
    _, raw = make_client()
    t0 = timezone.now()
    first = job_of(submit(raw))
    finish(first.run_id, at=t0)
    second = job_of(submit(raw))                                         # queued: active
    purge = lambda at: PurgeExpiredFiles(TaxFetchGateway(), clock=lambda: at).run_once()
    assert purge(t0 + timedelta(hours=4)) == 0 and files_on_disk(tmp_path)     # R13: a run is active
    finish(second.run_id, at=t0 + timedelta(hours=2))
    assert purge(t0 + timedelta(hours=4)) == 0 and files_on_disk(tmp_path)     # second's window still open
    assert purge(t0 + timedelta(hours=5, seconds=1)) == 1 and not files_on_disk(tmp_path)


@pytest.mark.django_db
def test_downloads_stop_at_expiry_even_before_the_purge_runs():
    _, raw = make_client()
    job = job_of(submit(raw))
    finish(job.run_id, at=timezone.now() - timedelta(hours=3, seconds=5))
    file_id = FetchedFile.objects.get().pk
    assert http(raw).get(f"/api/v1/jobs/{job.id}/files/{file_id}").json()["code"] == "files_expired"


@pytest.mark.django_db
def test_staff_files_are_never_purged(tmp_path):
    staff = engine.add_customer(pan=PAN, password="pw", consent_note="staff")
    run = engine.request_run(staff, "ais")
    finish(run.pk, at=timezone.now() - timedelta(days=2))
    assert PurgeExpiredFiles(TaxFetchGateway()).run_once() == 0
    assert TaxFetchGateway().purge_files_if(staff.pk, lambda: True, actor=None, reason="x") == -1
    assert TaxFetchGateway().wipe_password_if_idle(staff.pk) is False
    assert files_on_disk(tmp_path) == [AIS_PDF[2]] and TaxCustomer.objects.get().portal_password() == "pw"


@pytest.mark.django_db
def test_client_can_delete_files_early(tmp_path):
    _, raw = make_client()
    job = job_of(submit(raw))
    r = http(raw).delete(f"/api/v1/jobs/{job.id}/files")
    assert r.status_code == 409 and r.json()["code"] == "job_in_progress"
    finish(job.run_id)
    r = http(raw).delete(f"/api/v1/jobs/{job.id}/files")
    assert r.status_code == 200 and r.json()["count"] == 1 and files_on_disk(tmp_path) == []
    assert http(raw).get(f"/api/v1/jobs/{job.id}").json()["files_deleted"] is True
    assert http(raw).delete(f"/api/v1/jobs/{job.id}/files").json()["count"] == 0


@pytest.mark.django_db
def test_a_disabled_client_cannot_submit():
    client, raw = make_client()
    ApiClient.objects.filter(pk=client.pk).update(is_active=False)
    assert submit(raw).json()["code"] == "client_disabled"
