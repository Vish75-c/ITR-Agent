import json

import pytest

from app import create_app

PAN, PASSWORD, FY = "ABCDE1234F", "Test@1234", "2025-26"


def make_client(mode="test"):
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "RATE_LIMIT_REQUESTS": 1000, "CAPTCHA_MODE": mode})
    c = app.test_client()
    c.post("/api/auth/pan", json={"pan": PAN})
    c.post("/api/auth/password", json={"password": PASSWORD, "secure_message_confirmed": True})
    return app, c


def start(c, fmt="json"):
    r = c.post(f"/api/ais/{FY}/captcha", json={"format": fmt})
    assert r.status_code == 200
    return r.json


def download(c, cid, answer, fmt="json"):
    return c.post(f"/api/ais/{FY}/download", json={"format": fmt, "captcha_id": cid, "captcha_answer": answer})


def test_requires_login():
    app = create_app({"TESTING": True, "SECRET_KEY": "t"})
    assert app.test_client().get("/api/ais").status_code == 401


def test_index_and_detail():
    _, c = make_client()
    idx = c.get("/api/ais").json
    assert idx["financial_years"][0] == FY and idx["captcha_required"]
    assert c.get(f"/api/ais/{FY}").json["pan"] == PAN
    assert c.get("/api/ais/1999-00").status_code == 404


def test_test_mode_json_download():
    _, c = make_client("test")
    ch = start(c)
    img = c.get(ch["image_url"])
    assert img.status_code == 200 and img.data[:4] == b"\x89PNG"
    r = download(c, ch["captcha_id"], "test01")
    assert r.status_code == 200 and r.json["filename"] == f"AIS_{PAN}_{FY}.json"
    f = c.get(r.json["download_url"])
    assert f.status_code == 200
    assert f.headers["Content-Disposition"] == f'attachment; filename="AIS_{PAN}_{FY}.json"'
    data = json.loads(f.data)
    assert data["pan"] == PAN and data["financial_year"] == FY
    # the link is single use
    assert c.get(r.json["download_url"]).status_code == 410


def test_pdf_download():
    _, c = make_client("test")
    ch = start(c, "pdf")
    r = download(c, ch["captcha_id"], "TEST01", "pdf")
    f = c.get(r.json["download_url"])
    assert f.mimetype == "application/pdf" and f.data[:5] == b"%PDF-"


def test_human_mode_rejects_test_answer_and_accepts_real_one():
    app, c = make_client("human")
    ch = start(c)
    assert download(c, ch["captcha_id"], "TEST01").json["code"] == "captcha_wrong"
    # a challenge cannot be reused after a wrong answer
    ch = start(c)
    answer = app.captchas.answer(ch["captcha_id"], PAN)
    assert download(c, ch["captcha_id"], answer).status_code == 200
    assert download(c, ch["captcha_id"], answer).json["code"] == "captcha_missing"


def test_answer_not_in_session_cookie():
    app, c = make_client("human")
    ch = start(c)
    answer = app.captchas.answer(ch["captcha_id"], PAN)
    cookie = c.get_cookie("taxdesk_session").value
    import base64, zlib
    payload = cookie.lstrip(".").split(".")[0]
    raw = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
    try:
        raw = zlib.decompress(raw)
    except zlib.error:
        pass
    assert answer.encode() not in raw


def test_captcha_bound_to_purpose():
    _, c = make_client("test")
    ch = start(c, "pdf")
    assert download(c, ch["captcha_id"], "TEST01", "json").json["code"] == "captcha_wrong_purpose"


def test_off_mode():
    _, c = make_client("off")
    assert start(c) == {"required": False}
    r = c.post(f"/api/ais/{FY}/download", json={"format": "json"})
    assert r.status_code == 200


def test_bad_mode_rejected():
    with pytest.raises(ValueError):
        create_app({"CAPTCHA_MODE": "nope"})
