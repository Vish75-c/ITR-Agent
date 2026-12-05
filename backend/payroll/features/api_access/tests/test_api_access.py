"""api_access: keys, authentication, rate limit, quota, error format and the commands."""

import threading
from datetime import datetime, timedelta
from io import StringIO
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.db import transaction
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.test import APIClient, APIRequestFactory

from payroll.features.api_access import keys, registration
from payroll.features.api_access.errors import ApiError
from payroll.features.api_access.http import ApiView
from payroll.features.api_access.models import ApiClient, ApiKey
from payroll.features.api_access.principal import ApiPrincipal
from payroll.features.api_access.quota import DailyQuotaPolicy
from payroll.features.api_access.throttling import ApiKeyRateThrottle, increment

IST = ZoneInfo("Asia/Kolkata")
ME = "/api/v1/me"


@pytest.fixture(autouse=True)
def fresh_cache(settings):
    settings.PUBLIC_API = {**settings.PUBLIC_API, "ALLOW_HTTP_WEBHOOKS": False}
    cache.clear()
    yield
    cache.clear()


def new_client(slug="quickloan", **limits):
    reg = registration.register_client(name=slug.title(), slug=slug, webhook_url="https://example.com/hook",
                                       **limits)
    _, new = registration.issue_key(reg.client, "production")
    return reg.client, new.raw


def http(raw=None):
    c = APIClient()
    if raw:
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    return c


# ---------------------------------------------------------------------- keys

def test_key_format_and_hash():
    new = keys.generate_key()
    assert keys.looks_like_key(new.raw) and new.raw.startswith(f"itr_live_{new.prefix}_")
    assert new.key_hash == keys.hash_key(new.raw) and new.raw not in repr(new)
    assert keys.generate_key().raw != new.raw
    for junk in ("", "abc", "itr_live_zzzzzzzz_" + "a" * 43, new.raw + "x", "Bearer " + new.raw):
        assert not keys.looks_like_key(junk)


@pytest.mark.django_db
def test_only_hashes_and_encrypted_secrets_are_stored():
    reg = registration.register_client(name="QuickLoan")
    _, new = registration.issue_key(reg.client)
    key = ApiKey.objects.get()
    assert new.raw not in (key.key_hash, key.prefix) and len(key.key_hash) == 64
    assert reg.webhook_secret not in reg.client.webhook_secret_encrypted
    assert ApiClient.objects.get().webhook_secret() == reg.webhook_secret
    assert reg.client.workspace == f"api-{reg.client.pk}"


# ------------------------------------------------------------- authentication

@pytest.mark.django_db
def test_valid_key_identifies_the_client():
    client, raw = new_client(rate_limit_per_minute=60, daily_quota=500)
    r = http(raw).get(ME)
    assert r.status_code == 200, r.content
    assert r.json() == {"client": {"name": "Quickloan", "slug": "quickloan"},
                        "limits": {"requests_per_minute": 60, "jobs_per_day": 500}, "webhook_configured": True}
    assert ApiKey.objects.get().last_used_at is not None


@pytest.mark.django_db
@pytest.mark.parametrize("header", [None, "Basic dXNlcjpwYXNz", "Token abc"])
def test_no_bearer_key_is_401_missing_api_key(header):
    c = APIClient()
    if header:
        c.credentials(HTTP_AUTHORIZATION=header)
    r = c.get(ME)
    assert r.status_code == 401 and r.json()["code"] == "missing_api_key"
    assert r["WWW-Authenticate"].startswith("Bearer")


@pytest.mark.django_db
@pytest.mark.parametrize("header", ["Bearer", "Bearer a b", "Bearer not-a-key",
                                    f"Bearer itr_live_0badc0de_{'A' * 43}"])
def test_bad_key_is_401_invalid_api_key(header):
    new_client()
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=header)
    r = c.get(ME)
    assert r.status_code == 401 and r.json()["code"] == "invalid_api_key", r.content
    assert "WWW-Authenticate" in r


@pytest.mark.django_db
def test_revoked_key_and_disabled_client():
    client, raw = new_client()
    other_key = registration.issue_key(client, "spare")[1].raw
    registration.revoke_key(ApiKey.objects.get(name="production").prefix)
    registration.revoke_key(ApiKey.objects.get(name="production").prefix)       # idempotent
    r = http(raw).get(ME)
    assert r.status_code == 401 and r.json()["code"] == "api_key_revoked"
    assert http(other_key).get(ME).status_code == 200                           # other keys still work

    ApiClient.objects.filter(pk=client.pk).update(is_active=False)
    r = http(other_key).get(ME)
    assert r.status_code == 403 and r.json()["code"] == "client_disabled"


@pytest.mark.django_db
def test_a_staff_session_is_not_an_api_key():
    user = get_user_model().objects.create_user("staff", password="pw-for-tests", is_staff=True)
    c = APIClient()
    c.force_login(user)
    r = c.get(ME)
    assert r.status_code == 401 and r.json()["code"] == "missing_api_key"


@pytest.mark.django_db
def test_last_used_is_written_at_most_once_a_minute():
    new_client()
    key = ApiKey.objects.get()
    t0 = datetime(2026, 12, 6, 10, 0, tzinfo=IST)
    key.touch(t0)
    key.touch(t0 + timedelta(seconds=30))
    assert ApiKey.objects.get().last_used_at == t0
    key.touch(t0 + timedelta(seconds=61))
    assert ApiKey.objects.get().last_used_at == t0 + timedelta(seconds=61)


# ---------------------------------------------------------------- rate limit

@pytest.mark.django_db
def test_rate_limit_per_client_over_http():
    _, raw = new_client("first", rate_limit_per_minute=3)
    _, other = new_client("second", rate_limit_per_minute=3)
    assert [http(raw).get(ME).status_code for _ in range(3)] == [200, 200, 200]
    r = http(raw).get(ME)
    assert r.status_code == 429 and r.json()["code"] == "rate_limited" and 0 < int(r["Retry-After"]) <= 60
    assert http(other).get(ME).status_code == 200                               # its own counter


def fake_request(client_pk=1, limit=10):
    client = SimpleNamespace(pk=client_pk, rate_limit_per_minute=limit, slug="x")
    return SimpleNamespace(user=ApiPrincipal(client=client, key_id=1))


def test_window_rolls_over_and_zero_means_no_limit():
    now = [1_000_020.0]
    throttle = ApiKeyRateThrottle(clock=lambda: now[0])
    req = fake_request(limit=2)
    assert [throttle.allow_request(req, None) for _ in range(3)] == [True, True, False]
    assert throttle.wait() == pytest.approx(60 - (now[0] % 60))
    now[0] += 60
    assert throttle.allow_request(req, None) is True
    unlimited = fake_request(client_pk=2, limit=0)
    assert all(throttle.allow_request(unlimited, None) for _ in range(500))


def test_counter_is_exact_under_concurrency():
    """50 threads x 40 increments: a read-modify-write counter would lose some."""
    def work():
        for _ in range(40):
            increment("race-test", ttl=60)

    threads = [threading.Thread(target=work) for _ in range(50)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert cache.get("race-test") == 2000


def test_exactly_the_limit_is_allowed_under_concurrency():
    throttle = ApiKeyRateThrottle(clock=lambda: 1_000_020.0)
    req, allowed, barrier = fake_request(limit=10), [], threading.Barrier(40)

    def call():
        barrier.wait()
        allowed.append(throttle.allow_request(req, None))

    threads = [threading.Thread(target=call) for _ in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert allowed.count(True) == 10


# --------------------------------------------------------------------- quota

class Counter:
    def __init__(self, n):
        self.n, self.since = n, None

    def jobs_since(self, client, since):
        self.since = since
        return self.n


def test_quota_counts_from_midnight_ist_and_says_when_it_resets():
    now = datetime(2026, 12, 6, 22, 0, tzinfo=IST)
    client = SimpleNamespace(daily_quota=5)
    DailyQuotaPolicy(Counter(4), clock=lambda: now).ensure_within(client)        # one left: fine
    counter = Counter(5)
    with pytest.raises(ApiError) as e:
        DailyQuotaPolicy(counter, clock=lambda: now).ensure_within(client)
    assert counter.since == datetime(2026, 12, 6, 0, 0, tzinfo=IST)
    assert (e.value.code, e.value.status_code, e.value.retry_after) == ("daily_quota_exceeded", 429, 2 * 3600)
    DailyQuotaPolicy(Counter(10**6), clock=lambda: now).ensure_within(SimpleNamespace(daily_quota=0))


@pytest.mark.django_db(transaction=True)     # no wrapping test transaction: autocommit, as in a view
def test_client_lock_needs_a_transaction():
    client, _ = new_client()
    with pytest.raises(RuntimeError):
        ApiClient.objects.lock(client.pk)
    with transaction.atomic():
        assert ApiClient.objects.lock(client.pk).pk == client.pk


# --------------------------------------------------------------- error format

class EchoBody(serializers.Serializer):
    pan = serializers.RegexField(r"^[A-Z]{5}[0-9]{4}[A-Z]$")


class EchoView(ApiView):
    def post(self, request):
        data = EchoBody(data=request.data)
        data.is_valid(raise_exception=True)
        if data.validated_data["pan"] == "BOOMB0000B":
            raise KeyError("a bug")
        return Response({"ok": True})


@pytest.mark.django_db
def test_errors_use_code_and_message():
    _, raw = new_client()
    factory = APIRequestFactory()
    auth = {"HTTP_AUTHORIZATION": f"Bearer {raw}"}

    r = EchoView.as_view()(factory.post("/x", {"pan": "nope"}, format="json", **auth))
    assert r.status_code == 400
    assert r.data["code"] == "invalid_request" and "pan" in r.data["fields"]

    r = EchoView.as_view()(factory.post("/x", "{bad json", content_type="application/json", **auth))
    assert r.status_code == 400 and r.data["code"] == "invalid_json"

    r = EchoView.as_view()(factory.post("/x", {"pan": "BOOMB0000B"}, format="json", **auth))
    assert r.status_code == 500 and r.data == {"code": "internal_error",
                                               "message": "Something went wrong on our side."}

    r = EchoView.as_view()(factory.post("/x", {"pan": "ABCDE1234F"}, format="json", **auth))
    assert r.status_code == 200


# ----------------------------------------------------------------- commands

@pytest.mark.django_db
def test_commands_register_issue_revoke_and_rotate():
    out = StringIO()
    call_command("create_api_client", "--name", "QuickLoan", "--webhook-url", "https://ql.example/hook",
                 "--rate", "30", "--quota", "100", stdout=out)
    text = out.getvalue()
    raw = next(w for w in text.split() if w.startswith("itr_live_"))
    secret = next(w for w in text.split() if w.startswith("whsec_"))
    client = ApiClient.objects.get(slug="quickloan")
    assert (client.rate_limit_per_minute, client.daily_quota, client.webhook_secret()) == (30, 100, secret)
    assert http(raw).get(ME).status_code == 200

    out = StringIO()
    call_command("issue_api_key", "--client", "quickloan", "--name", "staging", stdout=out)
    second = next(w for w in out.getvalue().split() if w.startswith("itr_live_"))
    call_command("revoke_api_key", "--prefix", raw.split("_")[2], stdout=StringIO())
    assert http(raw).get(ME).status_code == 401
    assert http(second).get(ME).status_code == 200

    out = StringIO()
    call_command("rotate_webhook_secret", "--client", "quickloan", stdout=out)
    assert ApiClient.objects.get().webhook_secret() == out.getvalue().split()[-1] != secret

    with pytest.raises(CommandError, match="already exists"):
        call_command("create_api_client", "--name", "QuickLoan", stdout=StringIO())
    with pytest.raises(CommandError, match="https://"):
        call_command("create_api_client", "--name", "Other", "--webhook-url", "http://10.0.0.5/x", stdout=StringIO())
    with pytest.raises(CommandError, match="No key"):
        call_command("revoke_api_key", "--prefix", "00000000", stdout=StringIO())
    assert ApiClient.objects.count() == 1                       # the failed creations left nothing
