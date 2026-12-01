"""TaxDesk (mock) API - backend for a fake income-tax e-filing portal.

The React frontend (../frontend, port 8300) calls this JSON API (port 8301)
through the Vite proxy, so the browser sees one origin and one session cookie.

Phase 1: login (PAN -> secure message -> password -> optional OTP), dashboard,
15-minute session timeout, lockout after 3 wrong passwords, rate limiting and
a surprise notice popup for some users.
Phase 2: AIS page data, CAPTCHA-protected AIS download (JSON / PDF).
Phase 3: View Filed Returns with Download Form / Receipt / JSON per year.

This is NOT a government website. All data is fictional.
"""

import hmac
import json
import os
import re
import secrets
import time
from collections import defaultdict, deque
from functools import wraps
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, Response, g, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

import captcha
from documents import (filed_return_data, render_ais_pdf, render_itr_form_pdf,
                       render_itr_v_pdf)

RETURN_DOCS = ("form", "receipt", "json")

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR.parent / ".env")

PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")


def env_int(name, default):
    return int(os.environ.get(name, default))


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    API_PORT = env_int("API_PORT", 8301)
    DATA_FILE = Path(os.environ.get("TAXPAYER_DATA", BASE_DIR / "data" / "taxpayers.json"))
    SESSION_TIMEOUT_SECONDS = env_int("SESSION_TIMEOUT_MINUTES", 15) * 60
    MAX_LOGIN_ATTEMPTS = env_int("MAX_LOGIN_ATTEMPTS", 3)
    LOCKOUT_SECONDS = env_int("LOCKOUT_MINUTES", 30) * 60
    MAX_OTP_ATTEMPTS = env_int("MAX_OTP_ATTEMPTS", 3)
    TEST_OTP = os.environ.get("TEST_OTP", "123456")
    RATE_LIMIT_REQUESTS = env_int("RATE_LIMIT_REQUESTS", 60)
    RATE_LIMIT_WINDOW_SECONDS = env_int("RATE_LIMIT_WINDOW_SECONDS", 10)
    CAPTCHA_MODE = os.environ.get("CAPTCHA_MODE", "test").strip().lower()  # test | human | off
    CAPTCHA_TEST_ANSWER = os.environ.get("CAPTCHA_TEST_ANSWER", "TEST01")
    DOWNLOAD_TOKEN_SECONDS = env_int("DOWNLOAD_TOKEN_SECONDS", 60)
    # Which filed-return downloads ask for a CAPTCHA: none | json | all
    FILED_RETURN_CAPTCHA = os.environ.get("FILED_RETURN_CAPTCHA", "json").strip().lower()
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_NAME = "taxdesk_session"


# --------------------------------------------------------------------------- data

def load_taxpayers(path):
    raw = json.loads(Path(path).read_text())
    people = {}
    for tp in raw["taxpayers"]:
        tp = dict(tp)
        # Keep only a hash in memory; the plaintext test password lives in the data file.
        tp["password_hash"] = generate_password_hash(tp.pop("password"))
        people[tp["pan"]] = tp
    return people


def mask_pan(pan):
    return pan[:2] + "XXXXX" + pan[-3:]


def mask_mobile(mobile):
    return "XXXXXX" + mobile[-4:]


def public_profile(tp):
    return {
        "pan": tp["pan"],
        "masked_pan": mask_pan(tp["pan"]),
        "name": tp["name"],
        "dob": tp["dob"],
        "email": tp["email"],
        "masked_mobile": mask_mobile(tp["mobile"]),
        "otp_enabled": tp["otp_enabled"],
    }


def error(message, status, **extra):
    return jsonify({"error": message, **extra}), status


# ----------------------------------------------------------- in-memory security state

class SecurityState:
    """Failed-login counters, lockouts and per-IP request logs (reset on restart)."""

    def __init__(self):
        self.failed = defaultdict(int)
        self.locked_until = {}
        self.hits = defaultdict(deque)

    def is_locked(self, pan):
        until = self.locked_until.get(pan)
        if until and until > time.time():
            return True
        if until:
            self.locked_until.pop(pan, None)
            self.failed.pop(pan, None)
        return False

    def record_failure(self, pan, max_attempts, lockout_seconds):
        self.failed[pan] += 1
        if self.failed[pan] >= max_attempts:
            self.locked_until[pan] = time.time() + lockout_seconds
        return max(0, max_attempts - self.failed[pan])

    def reset(self, pan):
        self.failed.pop(pan, None)
        self.locked_until.pop(pan, None)

    def too_many_requests(self, ip, limit, window):
        now = time.time()
        q = self.hits[ip]
        while q and q[0] <= now - window:
            q.popleft()
        q.append(now)
        return len(q) > limit


class DownloadTokens:
    """One-time download links: a passed CAPTCHA turns into a token, the token into a file."""

    def __init__(self):
        self._items = {}

    def issue(self, owner, ttl, **file_info):
        now = time.time()
        for t in [t for t, e in self._items.items() if e["expires"] <= now]:
            del self._items[t]
        token = secrets.token_urlsafe(18)
        self._items[token] = {"owner": owner, "expires": now + ttl, **file_info}
        return token

    def redeem(self, token, owner):
        e = self._items.pop(token, None)
        if not e or e["owner"] != owner or e["expires"] <= time.time():
            return None
        return e


# ---------------------------------------------------------------------------- app

def create_app(overrides=None):
    app = Flask(__name__)
    app.config.from_object(Config)
    if overrides:
        app.config.update(overrides)

    app.taxpayers = load_taxpayers(app.config["DATA_FILE"])
    app.security = SecurityState()
    app.captchas = captcha.CaptchaStore()
    app.downloads = DownloadTokens()
    if app.config["CAPTCHA_MODE"] not in captcha.VALID_MODES:
        raise ValueError(f"CAPTCHA_MODE must be one of {captcha.VALID_MODES}")
    if app.config["FILED_RETURN_CAPTCHA"] not in ("none", "json", "all"):
        raise ValueError("FILED_RETURN_CAPTCHA must be one of none, json, all")

    # ---- request hooks

    @app.before_request
    def rate_limit():
        window = app.config["RATE_LIMIT_WINDOW_SECONDS"]
        if app.security.too_many_requests(request.remote_addr or "unknown",
                                          app.config["RATE_LIMIT_REQUESTS"], window):
            resp, status = error("Too many requests. Please wait and try again.", 429,
                                 code="too_many_requests", retry_after=window)
            resp.headers["Retry-After"] = str(window)
            return resp, status
        return None

    @app.before_request
    def load_user():
        g.user = None
        g.expired = False
        pan = session.get("pan")
        if not pan:
            return None
        if time.time() - session.get("last_seen", 0) > app.config["SESSION_TIMEOUT_SECONDS"]:
            session.clear()
            g.expired = True
            return None
        g.user = app.taxpayers.get(pan)
        session["last_seen"] = time.time()
        return None

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if g.user is None:
                if g.expired:
                    return error("Your session has expired. Please log in again.", 401, code="session_expired")
                return error("Please log in.", 401, code="not_logged_in")
            return view(*args, **kwargs)
        return wrapped

    def complete_login(pan):
        session.clear()
        session["pan"] = pan
        session["last_seen"] = time.time()
        session["login_at"] = time.strftime("%d-%b-%Y %H:%M")
        app.security.reset(pan)
        return jsonify({"next": "dashboard", "user": public_profile(app.taxpayers[pan])})

    def locked_response(pan):
        session.pop("login_pan", None)  # a locked login has to start again from the PAN step
        return error(f"Too many incorrect password attempts. Account {mask_pan(pan)} is locked.",
                     423, code="account_locked")

    # ---- auth

    @app.get("/api/auth/state")
    def auth_state():
        """Which login step the browser is on (lets the React app survive a refresh)."""
        if g.user:
            return jsonify({"stage": "authenticated", "user": public_profile(g.user)})
        if session.get("otp_pan") in app.taxpayers:
            return jsonify({"stage": "otp",
                            "masked_mobile": mask_mobile(app.taxpayers[session["otp_pan"]]["mobile"])})
        if session.get("login_pan") in app.taxpayers:
            tp = app.taxpayers[session["login_pan"]]
            return jsonify({"stage": "password", "masked_pan": mask_pan(tp["pan"]),
                            "secure_message": tp["secure_message"]})
        return jsonify({"stage": "pan", "expired": g.expired})

    @app.post("/api/auth/pan")
    def auth_pan():
        pan = str((request.get_json(silent=True) or {}).get("pan", "")).strip().upper()
        if not PAN_RE.match(pan):
            return error("Enter a valid PAN (e.g. ABCDE1234F).", 400, code="invalid_pan")
        if pan not in app.taxpayers:
            return error("This PAN is not registered on TaxDesk. Please check and try again.", 404,
                         code="unknown_pan")
        session.clear()
        session["login_pan"] = pan
        tp = app.taxpayers[pan]
        return jsonify({"next": "password", "masked_pan": mask_pan(pan),
                        "secure_message": tp["secure_message"]})

    @app.post("/api/auth/password")
    def auth_password():
        pan = session.get("login_pan")
        if pan not in app.taxpayers:
            return error("Please enter your PAN first.", 400, code="pan_required")
        if app.security.is_locked(pan):
            return locked_response(pan)
        body = request.get_json(silent=True) or {}
        if body.get("secure_message_confirmed") is not True:
            return error("Please confirm your secure access message before continuing.", 400,
                         code="secure_message_not_confirmed")
        tp = app.taxpayers[pan]
        if not check_password_hash(tp["password_hash"], str(body.get("password", ""))):
            left = app.security.record_failure(pan, app.config["MAX_LOGIN_ATTEMPTS"],
                                               app.config["LOCKOUT_SECONDS"])
            if left == 0:
                return locked_response(pan)
            return error(f"Invalid password. {left} attempt{'s' if left != 1 else ''} remaining "
                         "before your account is locked.", 401, code="wrong_password", attempts_left=left)
        if tp["otp_enabled"]:
            session.pop("login_pan", None)
            session["otp_pan"] = pan
            session["otp_attempts"] = 0
            return jsonify({"next": "otp", "masked_mobile": mask_mobile(tp["mobile"])})
        return complete_login(pan)

    @app.post("/api/auth/otp")
    def auth_otp():
        pan = session.get("otp_pan")
        if pan not in app.taxpayers:
            return error("Please start the login again.", 400, code="pan_required")
        otp = str((request.get_json(silent=True) or {}).get("otp", "")).strip()
        if hmac.compare_digest(otp, app.config["TEST_OTP"]):
            return complete_login(pan)
        session["otp_attempts"] = session.get("otp_attempts", 0) + 1
        left = app.config["MAX_OTP_ATTEMPTS"] - session["otp_attempts"]
        if left <= 0:
            session.clear()
            return error("Too many incorrect OTPs. Please start the login again.", 401,
                         code="otp_attempts_exceeded")
        return error(f"Incorrect OTP. {left} attempt{'s' if left != 1 else ''} remaining.", 401,
                     code="wrong_otp", attempts_left=left)

    @app.post("/api/auth/logout")
    def logout():
        session.clear()
        return jsonify({"ok": True})

    # ---- dashboard

    @app.get("/api/me")
    @login_required
    def me():
        return jsonify(public_profile(g.user))

    @app.get("/api/dashboard")
    @login_required
    def dashboard():
        tp = g.user
        latest_fy = sorted(tp["ais"])[-1] if tp["ais"] else None
        returns = [{k: r[k] for k in ("assessment_year", "itr_form", "filing_date", "ack_no", "status")}
                   for r in tp["filed_returns"]]
        return jsonify({
            "user": public_profile(tp),
            "login_at": session.get("login_at"),
            "show_notice": bool(tp["show_notice"] and not session.get("notice_dismissed")),
            "latest_return": returns[0] if returns else None,
            "latest_ais_fy": latest_fy,
            "pending_actions": 0,
            "filed_returns": returns,
        })

    @app.post("/api/notice/dismiss")
    @login_required
    def dismiss_notice():
        session["notice_dismissed"] = True
        return jsonify({"ok": True})

    # ---- CAPTCHA + one-time download helpers (shared by AIS and filed returns)

    def captcha_challenge(purpose):
        cid = app.captchas.new(g.user["pan"], purpose)
        return jsonify({"required": True, "captcha_id": cid, "image_url": f"/api/captcha/{cid}.png",
                        "expires_in": captcha.TTL_SECONDS})

    def captcha_failure(body, purpose):
        """None if the CAPTCHA in `body` is right (or not needed), else an error response."""
        mode = app.config["CAPTCHA_MODE"]
        if mode == "off":
            return None
        ok, code = app.captchas.verify(body.get("captcha_id"), g.user["pan"], body.get("captcha_answer"),
                                       purpose, mode, app.config["CAPTCHA_TEST_ANSWER"])
        if ok:
            return None
        messages = {"captcha_wrong": "Invalid CAPTCHA. Please try again.",
                    "captcha_expired": "CAPTCHA expired. Please try again."}
        return error(messages.get(code, "Please complete the CAPTCHA."), 400, code=code)

    def issue_download(filename, **info):
        token = app.downloads.issue(g.user["pan"], app.config["DOWNLOAD_TOKEN_SECONDS"],
                                    filename=filename, **info)
        return jsonify({"download_url": f"/api/files/{token}", "filename": filename})

    # ---- AIS (phase 2)

    AIS_FORMATS = ("json", "pdf")

    def get_ais(fy):
        return g.user["ais"].get(fy)

    @app.get("/api/ais")
    @login_required
    def ais_index():
        years = sorted(g.user["ais"], reverse=True)
        return jsonify({"financial_years": years, "formats": list(AIS_FORMATS),
                        "captcha_required": app.config["CAPTCHA_MODE"] != "off"})

    @app.get("/api/ais/<fy>")
    @login_required
    def ais_detail(fy):
        ais = get_ais(fy)
        if ais is None:
            return error(f"No AIS for financial year {fy}.", 404, code="ais_not_found")
        return jsonify(ais)

    @app.post("/api/ais/<fy>/captcha")
    @login_required
    def ais_captcha(fy):
        fmt = str((request.get_json(silent=True) or {}).get("format", "")).lower()
        if get_ais(fy) is None or fmt not in AIS_FORMATS:
            return error("Unknown financial year or format.", 400, code="bad_request")
        if app.config["CAPTCHA_MODE"] == "off":
            return jsonify({"required": False})
        return captcha_challenge(f"ais:{fy}:{fmt}")

    @app.get("/api/captcha/<cid>.png")
    @login_required
    def captcha_image(cid):
        answer = app.captchas.answer(cid, g.user["pan"])
        if answer is None:
            return error("CAPTCHA expired. Please refresh.", 404, code="captcha_expired")
        return Response(captcha.render_png(answer), mimetype="image/png",
                        headers={"Cache-Control": "no-store"})

    @app.post("/api/ais/<fy>/download")
    @login_required
    def ais_download(fy):
        body = request.get_json(silent=True) or {}
        fmt = str(body.get("format", "")).lower()
        if get_ais(fy) is None or fmt not in AIS_FORMATS:
            return error("Unknown financial year or format.", 400, code="bad_request")
        failure = captcha_failure(body, f"ais:{fy}:{fmt}")
        if failure:
            return failure
        return issue_download(f"AIS_{g.user['pan']}_{fy}.{fmt}", kind="ais", fy=fy, format=fmt)

    # ---- filed returns (phase 3)

    def find_return(ack):
        return next((r for r in g.user["filed_returns"] if r["ack_no"] == ack), None)

    def doc_needs_captcha(doc):
        setting = app.config["FILED_RETURN_CAPTCHA"]
        return app.config["CAPTCHA_MODE"] != "off" and (setting == "all" or (setting == "json" and doc == "json"))

    def return_filename(ret, doc):
        if doc == "receipt":
            return f"ITR-V_{ret['ack_no']}.pdf"
        ext = "json" if doc == "json" else "pdf"
        return f"ITR_{ret['itr_form']}_{ret['ack_no']}.{ext}"

    @app.get("/api/filed-returns")
    @login_required
    def filed_returns():
        keys = ("assessment_year", "itr_form", "filing_type", "filing_date", "ack_no", "status")
        return jsonify({
            "returns": [{k: r[k] for k in keys} for r in g.user["filed_returns"]],  # newest first
            "captcha_for": [d for d in RETURN_DOCS if doc_needs_captcha(d)],
        })

    @app.post("/api/filed-returns/<ack>/captcha")
    @login_required
    def filed_return_captcha(ack):
        doc = str((request.get_json(silent=True) or {}).get("doc", "")).lower()
        if find_return(ack) is None or doc not in RETURN_DOCS:
            return error("Unknown return or document.", 400, code="bad_request")
        if not doc_needs_captcha(doc):
            return jsonify({"required": False})
        return captcha_challenge(f"itr:{ack}:{doc}")

    @app.post("/api/filed-returns/<ack>/download")
    @login_required
    def filed_return_download(ack):
        body = request.get_json(silent=True) or {}
        doc = str(body.get("doc", "")).lower()
        ret = find_return(ack)
        if ret is None or doc not in RETURN_DOCS:
            return error("Unknown return or document.", 400, code="bad_request")
        if doc_needs_captcha(doc):
            failure = captcha_failure(body, f"itr:{ack}:{doc}")
            if failure:
                return failure
        return issue_download(return_filename(ret, doc), kind="itr", ack=ack, doc=doc)

    @app.get("/api/files/<token>")
    @login_required
    def download_file(token):
        item = app.downloads.redeem(token, g.user["pan"])
        if item is None:
            return error("This download link has expired. Please start the download again.", 410,
                         code="download_expired")
        if item["kind"] == "ais":
            ais = get_ais(item["fy"])
            if item["format"] == "json":
                body, mimetype = json.dumps(ais, indent=2).encode(), "application/json"
            else:
                body, mimetype = render_ais_pdf(ais), "application/pdf"
        elif item["kind"] == "itr":
            ret = find_return(item["ack"])
            if ret is None:
                return error("Unknown file.", 404, code="not_found")
            data = filed_return_data(g.user, ret)
            if item["doc"] == "json":
                body, mimetype = json.dumps(data, indent=2).encode(), "application/json"
            elif item["doc"] == "form":
                body, mimetype = render_itr_form_pdf(data), "application/pdf"
            else:
                body, mimetype = render_itr_v_pdf(data), "application/pdf"
        else:
            return error("Unknown file.", 404, code="not_found")
        return Response(body, mimetype=mimetype, headers={
            "Content-Disposition": f'attachment; filename="{item["filename"]}"',
            "Cache-Control": "no-store",
        })

    @app.errorhandler(404)
    def not_found(_e):
        return error("Not found.", 404, code="not_found")

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=app.config["API_PORT"], debug=os.environ.get("FLASK_DEBUG") == "1")
