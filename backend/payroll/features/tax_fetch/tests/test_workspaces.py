"""Phase 1 of the client API: workspaces, the one-PAN-in-flight claim guard and run_finished.

None of this changes the staff app: its customers live in the "" workspace with the paths,
rules and screens they always had. These tests need no portal.
"""

import threading

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, close_old_connections, connections
from django.utils import timezone
from rest_framework.test import APIClient

from payroll.features.tax_fetch import services
from payroll.features.tax_fetch.models import STAFF_WORKSPACE, FetchRun, TaxCustomer, workspace_dir_name
from payroll.features.tax_fetch.signals import run_finished
from payroll.features.tax_fetch.worker import RunExecutor

PAN = "ABCDE1234F"


@pytest.fixture(autouse=True)
def private_media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    settings.TAX_FETCH = {**settings.TAX_FETCH, "MEDIA_DIR": tmp_path / "tax_fetch",
                          "PORTAL_URL": "http://localhost:8300"}


def staff_customer(pan=PAN):
    return services.add_customer(pan=pan, name="Staff Copy", password="pw", consent_note="test")


def workspace_customer(workspace, pan=PAN, password="pw"):
    """A customer as another feature (the client API) would create it."""
    c = TaxCustomer(workspace=workspace, pan=pan, consent_given_at=timezone.now(), consent_note="test")
    c.set_portal_password(password)
    c.save()
    return c


@pytest.fixture
def api(db):
    user = get_user_model().objects.create_user("staff", password="pw-for-tests", is_staff=True)
    client = APIClient()
    client.force_authenticate(user)
    return client


# ------------------------------------------------------------------ workspaces

@pytest.mark.django_db
def test_staff_paths_are_unchanged_and_workspaces_get_their_own_tree(tmp_path):
    staff, other = staff_customer(), workspace_customer("api-7")
    assert staff.workspace == STAFF_WORKSPACE
    assert staff.files_dir == tmp_path / "tax_fetch" / PAN                       # as before
    assert other.files_dir == tmp_path / "tax_fetch" / "workspaces" / "api-7" / PAN
    with pytest.raises(ValueError):
        workspace_dir_name("../")


@pytest.mark.django_db
def test_one_pan_once_per_workspace():
    staff_customer()
    workspace_customer("api-1")
    workspace_customer("api-2")                     # same PAN, another workspace: allowed
    with pytest.raises(services.ServiceError) as e:
        staff_customer()                            # staff duplicate check: unchanged
    assert e.value.code == "duplicate_pan"
    with pytest.raises(IntegrityError):
        workspace_customer("api-1")                 # the database enforces it too


@pytest.mark.django_db
def test_an_api_customer_does_not_block_adding_the_staff_one():
    workspace_customer("api-1")
    assert staff_customer().workspace == STAFF_WORKSPACE


@pytest.mark.django_db
def test_staff_screens_show_only_staff_customers(api):
    staff = staff_customer()
    other = workspace_customer("api-1", pan="BCDPM5678L")
    ids = [c["id"] for c in api.get("/api/tax-fetch/customers/").json()]
    assert ids == [staff.pk]
    assert api.get(f"/api/tax-fetch/customers/{other.pk}/").status_code == 404
    assert api.post("/api/tax-fetch/runs/", {"customer": other.pk, "kind": "ais"}, format="json").status_code == 400
    assert api.post("/api/tax-fetch/runs/", {"customer": staff.pk, "kind": "ais"}, format="json").status_code == 201


# ------------------------------------------------------- one PAN in flight (R2)

@pytest.mark.django_db
def test_claim_skips_a_pan_already_in_flight_in_another_workspace():
    first = services.request_run(staff_customer(), "ais")
    second = services.request_run(workspace_customer("api-1"), "ais")
    third = services.request_run(workspace_customer("api-1", pan="BCDPM5678L"), "ais")

    assert services.claim_next_run("w1").pk == first.pk
    assert services.claim_next_run("w2").pk == third.pk        # PAN busy: the next PAN goes first
    assert services.claim_next_run("w3") is None               # still busy: stays queued
    assert FetchRun.objects.get(pk=second.pk).status == FetchRun.Status.QUEUED

    FetchRun.objects.filter(pk=first.pk).update(status=FetchRun.Status.DONE)
    assert services.claim_next_run("w3").pk == second.pk       # free again: claimed in order


@pytest.mark.django_db
def test_a_run_waiting_for_a_person_still_holds_the_pan():
    first = services.request_run(staff_customer(), "ais")
    services.request_run(workspace_customer("api-1"), "ais")
    services.claim_next_run("w1")
    FetchRun.objects.filter(pk=first.pk).update(status=FetchRun.Status.NEEDS_YOU)
    assert services.claim_next_run("w2") is None


@pytest.mark.django_db(transaction=True)
def test_parallel_claims_never_put_one_pan_in_flight_twice():
    """Two workers claim at the same instant; two queued runs share a PAN (different
    workspaces). Without the advisory lock both could be claimed. Repeated to catch races."""
    for attempt in range(5):
        FetchRun.objects.all().delete()
        TaxCustomer.objects.all().delete()
        services.request_run(workspace_customer("api-1"), "ais")
        services.request_run(workspace_customer("api-2"), "ais")
        barrier, claimed, errors = threading.Barrier(2), [], []

        def claim(name):
            try:
                close_old_connections()
                barrier.wait()
                run = services.claim_next_run(name)
                if run is not None:
                    claimed.append(run.pk)
            except Exception as e:  # noqa: BLE001 - surfaced by the assert below
                errors.append(e)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=claim, args=(f"w{i}",)) for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors, errors
        assert len(claimed) == 1, f"attempt {attempt}: {claimed}"
        assert FetchRun.objects.filter(status=FetchRun.Status.RUNNING).count() == 1


# --------------------------------------------------------------- run_finished

@pytest.fixture
def heard():
    events = []

    def receiver(sender, run, **kwargs):
        events.append((run.pk, run.status))

    run_finished.connect(receiver)
    yield events
    run_finished.disconnect(receiver)


@pytest.mark.django_db(transaction=True)
def test_worker_finish_announces_run_finished(heard):
    run = services.request_run(staff_customer(), "ais")
    services.claim_next_run("w")
    ex = RunExecutor()
    try:
        ex._finish(run, FetchRun.Status.DONE, summary={"years": []})
    finally:
        ex.shutdown()
    assert heard == [(run.pk, FetchRun.Status.DONE)]


@pytest.mark.django_db
def test_recovered_runs_are_announced(heard):
    run = services.request_run(staff_customer(), "ais")
    services.claim_next_run("w")
    assert services.recover_abandoned_runs("w") == 1
    assert heard == [(run.pk, FetchRun.Status.FAILED)]


@pytest.mark.django_db(transaction=True)
def test_a_failing_subscriber_never_breaks_the_finish(heard):
    def broken(sender, run, **kwargs):
        raise RuntimeError("subscriber bug")

    run_finished.connect(broken)
    run = services.request_run(staff_customer(), "ais")
    services.claim_next_run("w")
    ex = RunExecutor()
    try:
        ex._finish(run, FetchRun.Status.DONE)
    finally:
        ex.shutdown()
        run_finished.disconnect(broken)
    assert FetchRun.objects.get(pk=run.pk).status == FetchRun.Status.DONE
    assert heard == [(run.pk, FetchRun.Status.DONE)]          # other subscribers still heard it
