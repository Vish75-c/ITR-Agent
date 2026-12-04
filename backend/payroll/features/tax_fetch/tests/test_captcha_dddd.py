"""The ddddocr CAPTCHA reader (captcha_dddd.py) and when it is used."""

import subprocess
from types import SimpleNamespace

import pytest

from payroll.features.tax_fetch import captcha_dddd
from payroll.features.tax_fetch.captcha_dddd import DdddocrCaptchaReader, find_python
from payroll.features.tax_fetch.config import AgentConfig
from payroll.features.tax_fetch.navigator import CaptchaUnavailable

LIVE = "https://www.incometax.gov.in/iec/foportal"
MOCK = "http://localhost:8300"


@pytest.mark.parametrize("url, mode, effective", [
    (LIVE, "test", "ddddocr"),        # a canned test answer can never work on the live portal
    (LIVE, "ocr", "ddddocr"),         # the removed Tesseract mode
    (LIVE, "ddddocr", "ddddocr"),
    (LIVE, "auto", "auto"),
    (LIVE, "human", "human"),
    (MOCK, "test", "test"),           # the mock keeps its test answer (and its tests)
    (MOCK, "ddddocr", "ddddocr"),
    (MOCK, "ocr", "human"),
])
def test_captcha_mode_on_live_and_mock(url, mode, effective):
    assert AgentConfig(portal_url=url, captcha_mode=mode).effective_captcha_mode() == effective


def _run_returning(stdout=b"", returncode=0, stderr=b""):
    calls = []

    def run(cmd, **kw):
        calls.append((cmd, kw))
        return SimpleNamespace(stdout=stdout, returncode=returncode, stderr=stderr)
    return run, calls


def test_reader_sends_only_the_image_to_the_helper():
    run, calls = _run_returning(b"L506C\n")
    assert DdddocrCaptchaReader("/py", run=run).read(b"\x89PNG...") == "L506C"
    (cmd, kw), = calls
    assert cmd == ["/py", "-I", str(captcha_dddd.HELPER)] and kw["input"] == b"\x89PNG..."


def test_reader_failures_hand_over_to_a_person():
    run, _ = _run_returning(returncode=1, stderr=b"Traceback ...\nModuleNotFoundError: No module named 'ddddocr'")
    with pytest.raises(CaptchaUnavailable, match="No module named 'ddddocr'"):
        DdddocrCaptchaReader("/py", run=run).read(b"png")

    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 30)
    with pytest.raises(CaptchaUnavailable, match="longer than"):
        DdddocrCaptchaReader("/py", run=slow).read(b"png")

    def missing(cmd, **kw):
        raise FileNotFoundError(cmd[0])
    with pytest.raises(CaptchaUnavailable, match="no Python"):
        DdddocrCaptchaReader("/nowhere/python", run=missing).read(b"png")


def test_find_python_prefers_the_configured_one(monkeypatch, tmp_path):
    py = tmp_path / "python"
    py.write_text("")
    monkeypatch.setenv("TAX_FETCH_DDDDOCR_PYTHON", str(py))
    assert find_python() == str(py)
    monkeypatch.setenv("TAX_FETCH_DDDDOCR_PYTHON", str(tmp_path / "missing"))
    assert find_python() is None


def _ais_like_captcha(text="L506C"):
    """Black text crossed by teal lines on cream, like the live AIS CAPTCHA (316x81)."""
    Image = pytest.importorskip("PIL.Image")
    ImageDraw = pytest.importorskip("PIL.ImageDraw")
    ImageFont = pytest.importorskip("PIL.ImageFont")
    import io
    import random

    rnd = random.Random(7)
    im = Image.new("RGB", (316, 81), (245, 240, 210))
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 30)
    except OSError:
        font = ImageFont.load_default(size=30)
    d.text((40, 25), "  ".join(text), fill=(0, 0, 0), font=font)
    for _ in range(25):
        d.line([(rnd.randint(0, 316), rnd.randint(0, 81)), (rnd.randint(0, 316), rnd.randint(0, 81))],
               fill=(30, 150, 140), width=1)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


@pytest.mark.skipif(find_python() is None, reason="no Python with ddddocr (./start.sh sets up backend/.venv-captcha)")
def test_real_helper_reads_an_ais_like_captcha():
    reader = captcha_dddd.make_ddddocr_reader()
    assert reader.read(_ais_like_captcha("L506C")) == "L506C"
