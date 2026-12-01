import time

import pytest

from app import create_app

PAN = "ABCDE1234F"          # plain login
OTP_PAN = "CDEPK9012M"      # OTP enabled
NOTICE_PAN = "BCDPM5678L"   # shows notice popup
PASSWORD = "Test@1234"


@pytest.fixture
def client():
    app = create_app({"TESTING": True, "SECRET_KEY": "test", "RATE_LIMIT_REQUESTS": 1000})
    return app.test_client()


def login(c, pan=PAN, password=PASSWORD, confirm=True):
    assert c.post("/api/auth/pan", json={"pan": pan}).status_code == 200
    return c.post("/api/auth/password", json={"password": password, "secure_message_confirmed": confirm})


def test_pan_validation(client):
    assert client.post("/api/auth/pan", json={"pan": "bad"}).json["code"] == "invalid_pan"
    assert client.post("/api/auth/pan", json={"pan": "ZZZZZ9999Z"}).json["code"] == "unknown_pan"
    r = client.post("/api/auth/pan", json={"pan": "abcde1234f"})
    assert r.status_code == 200 and r.json["secure_message"] and r.json["masked_pan"] == "ABXXXXX34F"


def test_full_login_and_dashboard(client):
    assert client.get("/api/dashboard").status_code == 401
    r = login(client)
    assert r.status_code == 200 and r.json["next"] == "dashboard"
    d = client.get("/api/dashboard").json
    assert d["user"]["pan"] == PAN and d["latest_return"]["assessment_year"] == "2026-27"
    assert d["show_notice"] is False
    assert client.get("/api/auth/state").json["stage"] == "authenticated"
    client.post("/api/auth/logout")
    assert client.get("/api/dashboard").status_code == 401


def test_secure_message_must_be_confirmed(client):
    r = login(client, confirm=False)
    assert r.status_code == 400 and r.json["code"] == "secure_message_not_confirmed"


def test_lockout_after_three_wrong_passwords(client):
    assert login(client, password="x").json["attempts_left"] == 2
    assert login(client, password="x").json["attempts_left"] == 1
    assert login(client, password="x").status_code == 423
    # even the right password is refused while locked
    assert login(client).status_code == 423


def test_otp_flow(client):
    r = login(client, pan=OTP_PAN)
    assert r.json["next"] == "otp"
    assert client.get("/api/dashboard").status_code == 401
    assert client.post("/api/auth/otp", json={"otp": "000000"}).json["code"] == "wrong_otp"
    assert client.post("/api/auth/otp", json={"otp": "123456"}).json["next"] == "dashboard"
    assert client.get("/api/dashboard").status_code == 200


def test_notice_popup_and_dismiss(client):
    login(client, pan=NOTICE_PAN)
    assert client.get("/api/dashboard").json["show_notice"] is True
    client.post("/api/notice/dismiss")
    assert client.get("/api/dashboard").json["show_notice"] is False


def test_session_expires(client, monkeypatch):
    login(client)
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 16 * 60)
    r = client.get("/api/dashboard")
    assert r.status_code == 401 and r.json["code"] == "session_expired"


def test_rate_limit():
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "RATE_LIMIT_REQUESTS": 3})
    c = app.test_client()
    codes = [c.get("/api/auth/state").status_code for _ in range(5)]
    assert codes[:3] == [200, 200, 200] and codes[3] == 429
