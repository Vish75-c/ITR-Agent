"""Real threads, real Postgres: parallel requests stay correct (R1, R4, R5)."""

import threading

import pytest
from django.core.cache import cache
from django.db import connections

from payroll.features.fetch_jobs.models import FetchJob
from payroll.features.tax_fetch.models import FetchRun, TaxCustomer

from .helpers import make_client, submit

MOCK = "http://localhost:8300"


@pytest.fixture(autouse=True)
def env(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    settings.TAX_FETCH = {**settings.TAX_FETCH, "MEDIA_DIR": tmp_path / "tax_fetch", "PORTAL_URL": MOCK}
    settings.PUBLIC_API = {**settings.PUBLIC_API, "PORTAL_URL": MOCK}
    cache.clear()


def in_parallel(n, fn):
    """Run fn(i) in n threads released at the same instant; return the results by i."""
    barrier, results, errors = threading.Barrier(n), [None] * n, []

    def work(i):
        try:
            barrier.wait()
            results[i] = fn(i)
        except Exception as e:  # noqa: BLE001 - reported below
            errors.append(e)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=work, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    return results


@pytest.mark.django_db(transaction=True)
def test_parallel_submits_for_one_pan_queue_exactly_one_job():
    """R1: 10 requests, same client and PAN, different passwords, at once."""
    _, raw = make_client()
    responses = in_parallel(10, lambda i: submit(raw, body={"password": f"pass-{i}"}))
    codes = sorted(r.status_code for r in responses)
    assert codes == [202] + [409] * 9, codes
    winner = next(i for i, r in enumerate(responses) if r.status_code == 202)
    assert FetchJob.objects.count() == 1 and FetchRun.objects.count() == 1
    assert TaxCustomer.objects.get().portal_password() == f"pass-{winner}"   # never a loser's password


@pytest.mark.django_db(transaction=True)
def test_parallel_submits_never_exceed_the_daily_quota():
    """R4: quota 3, 10 different PANs at once."""
    _, raw = make_client(daily_quota=3)
    pans = [f"AAAAA{1000 + i}A" for i in range(10)]
    responses = in_parallel(10, lambda i: submit(raw, body={"pan": pans[i]}))
    codes = sorted(r.status_code for r in responses)
    assert codes == [202] * 3 + [429] * 7, codes
    assert FetchJob.objects.count() == 3 == FetchRun.objects.count()


@pytest.mark.django_db(transaction=True)
def test_parallel_retries_with_one_idempotency_key_create_one_job():
    """R5: a client retries the same request 8 times at once."""
    _, raw = make_client()
    responses = in_parallel(8, lambda i: submit(raw, key="retry-1"))
    assert sorted(r.status_code for r in responses) == [200] * 7 + [202]
    assert len({r.json()["job_id"] for r in responses}) == 1
    assert FetchJob.objects.count() == 1 and FetchRun.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_parallel_submits_from_different_clients_do_not_block_each_other():
    """Five clients, same PAN, at once: each gets its own job (own workspace)."""
    keys = [make_client(f"client{i}")[1] for i in range(5)]
    responses = in_parallel(5, lambda i: submit(keys[i]))
    assert [r.status_code for r in responses] == [202] * 5
    assert TaxCustomer.objects.count() == 5 and FetchRun.objects.count() == 5
