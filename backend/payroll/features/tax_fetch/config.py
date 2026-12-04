import os
from dataclasses import dataclass, field
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[3]


def _env_bool(name, default):
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes")


@dataclass
class AgentConfig:
    portal_url: str = field(default_factory=lambda: os.environ.get("TAX_PORTAL_URL", "http://localhost:8300"))
    # mock  : the bundled TaxDesk practice portal (fixed element ids, data-page attributes).
    # real  : a live portal with no data-page hints; login + navigation go through generic
    #         selectors and the LLM. Set TAX_FETCH_PORTAL_KIND=real for incometax.gov.in.
    # auto  : decide on the first page load (mock if a data-page attribute is present).
    portal_kind: str = field(default_factory=lambda: os.environ.get("TAX_FETCH_PORTAL_KIND", "auto"))
    headless: bool = field(default_factory=lambda: _env_bool("TAX_FETCH_HEADLESS", True))
    # Chromium refuses to start as root inside a container without --no-sandbox. Off by
    # default so a normal host launch keeps the sandbox; the Docker worker sets it to 1.
    no_sandbox: bool = field(default_factory=lambda: _env_bool("TAX_FETCH_NO_SANDBOX", False))
    # Stealth (opt-in): attach Playwright to a SeleniumBase CDP (undetected) Chrome. Off by
    # default: the live e-Filing portal answered "Request is not authenticated" through it,
    # while the installed Chrome launched by Playwright without automation flags (the
    # taxdocs-django setup, used for every non-local portal) logs in. Needs `seleniumbase`.
    stealth: bool = field(default_factory=lambda: _env_bool("TAX_FETCH_STEALTH", False))
    # Stealth only: use the unbranded Chromium (still supports extensions) instead of the
    # system Chrome. Required to load the extension that sets auth for an authenticated proxy.
    stealth_use_chromium: bool = field(default_factory=lambda: _env_bool("TAX_FETCH_STEALTH_CHROMIUM", False))
    # Optional proxy "IP:PORT" or "USER:PASS@IP:PORT" (stealth mode). With auth, also set
    # TAX_FETCH_STEALTH_CHROMIUM=1 so the proxy-auth extension can load.
    proxy: str = field(default_factory=lambda: os.environ.get("TAX_FETCH_PROXY", ""))
    # The real portal is slower and OTP/CAPTCHA pages can take a while; be generous.
    timeout_ms: int = field(default_factory=lambda: int(os.environ.get("TAX_FETCH_TIMEOUT_MS", "15000")))
    # Pause between actions so the agent stays well under the portal's rate limit.
    action_delay_ms: int = field(default_factory=lambda: int(os.environ.get("TAX_FETCH_ACTION_DELAY_MS", "250")))
    # test: type the portal's test OTP / CAPTCHA; human: ask a person.
    otp_mode: str = field(default_factory=lambda: os.environ.get("TAX_FETCH_OTP_MODE", "test"))
    test_otp: str = field(default_factory=lambda: os.environ.get("TAX_FETCH_TEST_OTP", "123456"))
    # CAPTCHA: test = type the portal's test answer (local mock only); ocr = clean the image
    # and read it with Tesseract on this machine (free, see captcha_ocr.py); auto = read the
    # image with the Claude Code CLI; human = show the image to a person. In ocr and auto
    # mode a CAPTCHA the reader cannot get through goes to a person when one is available.
    captcha_mode: str = field(default_factory=lambda: os.environ.get("TAX_FETCH_CAPTCHA_MODE", "test"))
    test_captcha: str = field(default_factory=lambda: os.environ.get("TAX_FETCH_TEST_CAPTCHA", "TEST01"))
    # auto mode only: the Claude Code model that reads the CAPTCHA image. Empty = the CLI's
    # own default (the logged-in account's model), which needs no API key.
    captcha_model: str = field(default_factory=lambda: os.environ.get("TAX_FETCH_CAPTCHA_MODEL", "") or None)
    # ocr mode: the characters the CAPTCHA can contain and how many it has (empty = any count).
    # Empty charset = A-Z and 0-9; on the local mock portal both default to its CAPTCHA (6 of
    # A-Z/2-9 without I, O, 0, 1).
    captcha_charset: str = field(default_factory=lambda: os.environ.get("TAX_FETCH_CAPTCHA_CHARSET", "").strip().upper())
    captcha_length: int = field(default_factory=lambda: int(os.environ.get("TAX_FETCH_CAPTCHA_LENGTH", "0") or 0))
    # ocr mode: answers Tesseract may submit for one CAPTCHA (each rejection shows a fresh image)
    # before it goes to a person.
    captcha_ocr_tries: int = field(default_factory=lambda: int(os.environ.get("TAX_FETCH_CAPTCHA_OCR_TRIES", "5")))
    max_human_captcha_tries: int = 3
    # How many more times to press Continue when the live portal answers "Request is not
    # authenticated" (EF500023) to the password step. EF500023 is the portal's session
    # handshake, not a password check: taxdocs-django sees it on the first submit and gets in
    # on the slower second one. Only EF500023 is retried; a wrong password never is.
    auth_retries: int = field(default_factory=lambda: int(os.environ.get("TAX_FETCH_AUTH_RETRIES", "2")))
    # Which documents to download for each filed return: receipt (the ITR-V PDF), json (the ITR
    # data), form (the portal's ITR PDF: ~75-90 s and ~25 MB each, so not by default).
    # Default: receipt,json. Add form to also keep the portal's own copy.
    return_docs: tuple = field(default_factory=lambda: tuple(
        d.strip().lower() for d in os.environ.get("TAX_FETCH_RETURN_DOCS", "receipt,json").split(",") if d.strip()))
    # Build the ITR PDF from the downloaded JSON (itr_pdf.py, ~1 s) instead of waiting for the
    # portal's. Saved as AY<year>/ITR_<form>_<ack>_from-json.pdf, marked as not the portal's copy.
    return_form_from_json: bool = field(default_factory=lambda: _env_bool("TAX_FETCH_RETURN_FORM_FROM_JSON", True))
    # Which AIS files to fetch for each financial year, in this order: json (the AIS Utility
    # file) and/or pdf (the printable statement). The first is the year's main file: if it
    # fails the year counts as not fetched; a later one failing is only noted.
    # Default: the PDF only (no CAPTCHA on the live portal, so it is much faster).
    # TAX_FETCH_AIS_DOCS=json,pdf for both, json for the JSON only.
    ais_docs: tuple = field(default_factory=lambda: tuple(
        d.strip().lower() for d in os.environ.get("TAX_FETCH_AIS_DOCS", "pdf").split(",")
        if d.strip().lower() in ("json", "pdf")) or ("pdf",))
    # When the AIS PDF is not fetched (refused as "too large to generate" or otherwise, no
    # download, a file failing its check, a timeout), fall back to the JSON (the AIS Utility
    # file) for that year, which asks for a CAPTCHA (a person, or OCR). The year is reported as
    # "AIS PDF <why>; fetched the JSON instead". 0 = report the year as not fetched.
    ais_json_if_pdf_too_large: bool = field(
        default_factory=lambda: _env_bool("TAX_FETCH_AIS_JSON_IF_PDF_TOO_LARGE", True))
    # How many years to fetch when no single year is asked for: AIS = the newest N financial
    # years the portal lists (the running year included); filed returns = the newest N
    # assessment years (every return filed for them). 0 = all.
    ais_years: int = field(default_factory=lambda: int(os.environ.get("TAX_FETCH_AIS_YEARS", "3") or 0))
    return_years: int = field(default_factory=lambda: int(os.environ.get("TAX_FETCH_RETURN_YEARS", "3") or 0))
    # Skip a filed return's document when it is already saved and looks complete (a filing's
    # Form / Receipt / JSON never change once it has an acknowledgement number). 0 = always download.
    skip_saved_returns: bool = field(default_factory=lambda: _env_bool("TAX_FETCH_SKIP_SAVED_RETURNS", True))
    # Downloads land here (private, git-ignored).
    media_dir: Path = field(default_factory=lambda: Path(
        os.environ.get("TAX_FETCH_MEDIA_DIR", BACKEND_DIR / "media" / "tax_fetch")))
    # LLM fallback for unexpected screens.
    # api (Anthropic SDK) | cli (Claude Code `claude -p`) | auto | none
    llm: str = field(default_factory=lambda: os.environ.get("TAX_FETCH_LLM", "auto"))
    llm_model: str = field(default_factory=lambda: os.environ.get("TAX_FETCH_LLM_MODEL", "claude-opus-5-5"))
    llm_effort: str = field(default_factory=lambda: os.environ.get("TAX_FETCH_LLM_EFFORT", "medium"))
    # fixed: deterministic route -- known selectors/clicks for every step (default). The LLM is
    #   used only when a fixed step cannot find its element (a layout change); see _llm_assist.
    # llm: Claude chooses every move to the AIS page / View Filed Returns.
    navigation: str = field(default_factory=lambda: os.environ.get("TAX_FETCH_NAVIGATION", "fixed"))
    # On a real portal every move (login, menus, download) may go through the LLM, so allow
    # more steps than the mock route needs.
    max_llm_steps: int = field(default_factory=lambda: int(os.environ.get("TAX_FETCH_MAX_LLM_STEPS", "10")))
    screenshot_dir: Path = field(default_factory=lambda: Path(
        os.environ.get("TAX_FETCH_SCREENSHOT_DIR", BACKEND_DIR / "media" / "tax_fetch" / "_screens")))


    def browser_launch_args(self):
        """Extra Chromium flags for the current environment (empty on a normal host)."""
        args = []
        if self.no_sandbox:
            # --disable-dev-shm-usage pairs with it: avoids Chromium filling a small /dev/shm.
            args += ["--no-sandbox", "--disable-dev-shm-usage"]
        return args

    def _is_local_portal(self):
        url = self.portal_url or ""
        return any(h in url for h in ("localhost", "127.0.0.1", "0.0.0.0"))

    def is_efiling_portal(self):
        """The live Income Tax e-Filing portal (login and AIS go through real_portal.py)."""
        return "incometax.gov.in" in (self.portal_url or "").lower()

    def use_stealth(self):
        """SeleniumBase stealth Chrome only when TAX_FETCH_STEALTH=1 (or stealth=True)."""
        return self.stealth

    def use_real_chrome(self):
        """Installed Chrome without automation flags for any non-local portal; the local mock
        keeps Playwright's bundled Chromium so tests stay lightweight."""
        return not self._is_local_portal()

    def effective_otp_mode(self):
        """A real portal's OTP is sent to the taxpayer and can only come from a person, so a
        non-local portal always uses human mode; the local mock keeps its test OTP."""
        return self.otp_mode if self._is_local_portal() else "human"

    def effective_captcha_mode(self):
        """A real portal's CAPTCHA cannot be answered with a canned test string, so a non-local
        portal never uses 'test': 'ocr' (Tesseract) and 'auto' (Claude Code CLI) still read the
        image, and anything else falls back to a person. The local mock keeps whatever mode is set."""
        if self._is_local_portal():
            return self.captcha_mode
        return self.captcha_mode if self.captcha_mode in ("ocr", "auto") else "human"

    # The bundled mock portal's CAPTCHA (mock_tax_portal/backend/captcha.py).
    MOCK_CAPTCHA_CHARSET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    MOCK_CAPTCHA_LENGTH = 6

    def effective_captcha_charset(self):
        if self.captcha_charset:
            return self.captcha_charset
        return self.MOCK_CAPTCHA_CHARSET if self._is_local_portal() else None

    def effective_captcha_length(self):
        if self.captcha_length:
            return self.captcha_length
        return self.MOCK_CAPTCHA_LENGTH if self._is_local_portal() else None


@dataclass(frozen=True)
class Credentials:
    pan: str
    password: str

    def __repr__(self):  # never print the password
        return f"Credentials(pan={self.pan!r}, password='***')"

    __str__ = __repr__
