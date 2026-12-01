import json

from app import create_app

PAN, PASSWORD = "ABCDE1234F", "Test@1234"


def make_client(**cfg):
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "RATE_LIMIT_REQUESTS": 1000, **cfg})
    c = app.test_client()
    c.post("/api/auth/pan", json={"pan": PAN})
    c.post("/api/auth/password", json={"password": PASSWORD, "secure_message_confirmed": True})
    return app, c


def fetch(c, ack, doc, **extra):
    r = c.post(f"/api/filed-returns/{ack}/download", json={"doc": doc, **extra})
    assert r.status_code == 200, r.json
    f = c.get(r.json["download_url"])
    assert f.status_code == 200
    return r.json["filename"], f


def test_list_newest_first():
    _, c = make_client()
    d = c.get("/api/filed-returns").json
    years = [r["assessment_year"] for r in d["returns"]]
    assert years == sorted(years, reverse=True) and len(years) == 3
    assert d["captcha_for"] == ["json"]


def test_form_and_receipt_without_captcha_json_with():
    _, c = make_client()
    ret = c.get("/api/filed-returns").json["returns"][0]
    ack, form = ret["ack_no"], ret["itr_form"]

    name, f = fetch(c, ack, "form")
    assert name == f"ITR_{form}_{ack}.pdf" and f.data[:5] == b"%PDF-"
    name, f = fetch(c, ack, "receipt")
    assert name == f"ITR-V_{ack}.pdf" and f.data[:5] == b"%PDF-"

    # JSON needs the CAPTCHA by default
    r = c.post(f"/api/filed-returns/{ack}/download", json={"doc": "json"})
    assert r.status_code == 400 and r.json["code"] == "captcha_missing"
    ch = c.post(f"/api/filed-returns/{ack}/captcha", json={"doc": "json"}).json
    name, f = fetch(c, ack, "json", captcha_id=ch["captcha_id"], captcha_answer="TEST01")
    data = json.loads(f.data)
    assert name == f"ITR_{form}_{ack}.json"
    assert data["pan"] == PAN and data["ack_no"] == ack and data["assessment_year"] == ret["assessment_year"]


def test_captcha_settings():
    _, c = make_client(FILED_RETURN_CAPTCHA="none")
    ack = c.get("/api/filed-returns").json["returns"][0]["ack_no"]
    assert c.post(f"/api/filed-returns/{ack}/captcha", json={"doc": "json"}).json == {"required": False}
    fetch(c, ack, "json")

    _, c = make_client(FILED_RETURN_CAPTCHA="all")
    assert c.get("/api/filed-returns").json["captcha_for"] == ["form", "receipt", "json"]
    r = c.post(f"/api/filed-returns/{ack}/download", json={"doc": "form"})
    assert r.json["code"] == "captcha_missing"


def test_other_users_return_not_reachable():
    app, c = make_client()
    other = app.taxpayers["BCDPM5678L"]["filed_returns"][0]["ack_no"]
    assert c.post(f"/api/filed-returns/{other}/download", json={"doc": "form"}).status_code == 400
