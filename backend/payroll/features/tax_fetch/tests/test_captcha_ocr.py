"""CAPTCHA pre-processing + Tesseract OCR (captcha_ocr.py, TAX_FETCH_CAPTCHA_MODE=ocr).

The pre-processing and parsing tests need only Pillow. The accuracy test runs the real
`tesseract` binary on the mock portal's own CAPTCHA images and is skipped without it.
"""

import importlib.util
import io
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from payroll.features.tax_fetch import AgentConfig
from payroll.features.tax_fetch.captcha_ocr import (Mask, TesseractCaptchaReader, clean, clean_text, find_lines,
                                                    make_tesseract_reader, normalise, remove_lines,
                                                    split_characters)
from payroll.features.tax_fetch.navigator import CaptchaUnavailable

MOCK_CAPTCHA = Path(__file__).resolve().parents[5] / "mock_tax_portal" / "backend" / "captcha.py"


def _png(img):
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _text_image(text="AB3", line=True):
    img = Image.new("RGB", (220, 70), (240, 240, 240))
    d = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=40)
    for i, ch in enumerate(text):
        d.text((20 + i * 60, 10), ch, font=font, fill=(20, 40, 80))
    if line:
        d.line([(0, 20), (219, 50)], fill=(90, 90, 90), width=2)
    return _png(img)


def test_strike_through_line_is_found_and_removed_but_characters_stay():
    mask = Mask.from_gray(normalise(_text_image()))
    lines = find_lines(mask)
    assert lines and abs(lines[0][1] - 20) <= 2 and abs(lines[0][2] - 50) <= 2
    cleaned = remove_lines(mask, lines)
    # Between the characters (x 5-15, before the first glyph) the line is gone ...
    assert not any(cleaned.rows[y][x] for x in range(0, 15) for y in range(15, 30))
    # ... and every character is still one separate blob.
    assert len(split_characters(cleaned, 3)) == 3
    assert len(split_characters(cleaned)) == 3


def test_split_characters_forces_the_expected_count():
    mask = clean(_text_image("AB3", line=False))
    assert len(split_characters(mask, 4)) == 4      # widest blob split
    assert len(split_characters(mask, 2)) == 2      # smallest merged into its neighbour


def test_light_text_on_dark_is_inverted():
    img = Image.new("L", (100, 40), 10)
    ImageDraw.Draw(img).text((10, 5), "X", font=ImageFont.load_default(size=28), fill=250)
    gray = normalise(_png(img))
    hist = gray.histogram()
    assert sum(hist[128:]) > sum(hist[:128])        # background is now light


def test_clean_text_keeps_the_alphabet_and_maps_lookalikes():
    assert clean_text(" ab 3x\n", "AB3") == "AB3"
    assert clean_text("O1S", "0I5ABC") == "0I5"     # not allowed -> its lookalike
    assert clean_text("a-b", "AB", uppercase=True) == "AB"


def _fake_tesseract(letters):
    """A stand-in for subprocess.run that 'reads' the next letter, in TSV like tesseract.
    Every second call is the confident one (90), the others are not (20)."""
    calls = []
    head = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"

    def run(cmd, input, capture_output, timeout):
        calls.append(cmd)
        ch = letters[min(len(calls) - 1, len(letters) - 1)]
        row = f"5\t1\t1\t1\t1\t1\t0\t0\t10\t10\t{90 if len(calls) % 2 == 0 else 20}\t{ch}\n"
        return subprocess.CompletedProcess(cmd, 0, (head + row).encode(), b"")

    return run, calls


def test_reader_picks_the_most_confident_rotation_per_character():
    # 3 characters x 2 rotations: each character's 2nd rotation is read with high confidence.
    run, calls = _fake_tesseract(["x", "A", "y", "B", "z", "3"])
    reader = TesseractCaptchaReader(charset="AB3XYZ", length=3, run=run, rotations=(0, 10))
    assert reader.read(_text_image()) == "AB3"
    assert len(calls) == 6 and all("--psm" in c and "10" in c for c in calls)
    assert "tessedit_char_whitelist=AB3XYZab3xyz" in calls[0]


def test_reader_errors_become_captcha_unavailable():
    def missing(*a, **k):
        raise FileNotFoundError("tesseract")

    with pytest.raises(CaptchaUnavailable, match="not installed"):
        TesseractCaptchaReader(run=missing).read(_text_image())

    def failing(cmd, **k):
        return subprocess.CompletedProcess(cmd, 1, b"", b"Error opening data file")

    with pytest.raises(CaptchaUnavailable, match="Error opening data file"):
        TesseractCaptchaReader(run=failing).read(_text_image())

    with pytest.raises(CaptchaUnavailable, match="could not open"):
        TesseractCaptchaReader(run=failing).read(b"not a picture")


def test_config_ocr_mode_and_mock_defaults(monkeypatch):
    local = AgentConfig(portal_url="http://localhost:8300", captcha_mode="ocr")
    assert local.effective_captcha_mode() == "ocr"
    assert local.effective_captcha_charset() == "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    assert local.effective_captcha_length() == 6
    live = AgentConfig(portal_url="https://eportal.incometax.gov.in/iec/foservices/#/login", captcha_mode="ocr")
    assert live.effective_captcha_mode() == "ocr"                 # ocr allowed on a real portal
    assert live.effective_captcha_charset() is None and live.effective_captcha_length() is None
    assert AgentConfig(portal_url=live.portal_url, captcha_mode="test").effective_captcha_mode() == "human"
    tuned = AgentConfig(portal_url=live.portal_url, captcha_charset="ABC123", captcha_length=5)
    assert tuned.effective_captcha_charset() == "ABC123" and tuned.effective_captcha_length() == 5


@pytest.mark.skipif(not TesseractCaptchaReader.available(), reason="tesseract not installed")
def test_reads_the_mock_portals_captcha():
    spec = importlib.util.spec_from_file_location("mock_captcha", MOCK_CAPTCHA)
    mock = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mock)
    reader = make_tesseract_reader(mock.ALPHABET, mock.LENGTH)
    texts = ["WK3DEG", "ZDPCF5", "4ERF5D", "HQD3DQ", "M7KX2P", "9BNUA6", "TRY8JS", "C4VWLE"]
    reads = [reader.read(mock.render_png(t, seed=i)) for i, t in enumerate(texts)]
    assert all(len(r) == mock.LENGTH for r in reads)
    chars = sum(a == b for r, t in zip(reads, texts) for a, b in zip(r, t))
    # ~78% of characters on 200 samples; leave room for Tesseract version differences.
    assert chars >= 0.55 * mock.LENGTH * len(texts), list(zip(texts, reads))
