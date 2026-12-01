import json
import os
import stat

import pytest

from payroll.features.tax_fetch import storage
from payroll.features.tax_fetch.checks import CheckFailed, check_ais_json

GOOD = {"pan": "ABCDE1234F", "financial_year": "2025-26", "salary": [], "interest": [], "dividends": [],
        "totals": {}}


def write(tmp_path, content):
    p = tmp_path / "f.json"
    p.write_text(content if isinstance(content, str) else json.dumps(content))
    return p


def test_good_file_passes(tmp_path):
    assert check_ais_json(write(tmp_path, GOOD), "ABCDE1234F", "2025-26")["pan"] == "ABCDE1234F"


@pytest.mark.parametrize("content, match", [
    ("not json", "not valid JSON"),
    ([1, 2], "not an object"),
    ({**GOOD, "pan": "ZZZZZ9999Z"}, "PAN"),
    ({**GOOD, "financial_year": "2024-25"}, "FY"),
    ({k: v for k, v in GOOD.items() if k != "totals"}, "totals"),
])
def test_bad_files_fail(tmp_path, content, match):
    with pytest.raises(CheckFailed, match=match):
        check_ais_json(write(tmp_path, content), "ABCDE1234F", "2025-26")


def test_store_is_private_and_stays_inside_media(tmp_path):
    media = tmp_path / "media"
    src = write(tmp_path, GOOD)
    before = stat.S_IMODE(os.stat(tmp_path).st_mode)
    final = storage.store(src, storage.ais_path(media, "ABCDE1234F", "2025-26"), media)
    assert final.parent == media / "ABCDE1234F" / "FY2025-26"
    assert final.name.startswith("AIS_") and final.suffix == ".json"
    assert stat.S_IMODE(os.stat(final).st_mode) == 0o600
    for d in (final.parent, final.parent.parent, media):
        assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(tmp_path).st_mode) == before  # nothing above media touched
    assert len(storage.sha256_of(final)) == 64


# ------------------------------------------------------------- phase 5b: returns

from payroll.features.tax_fetch.checks import check_return_json, check_return_pdf


def tiny_pdf(text):
    """A minimal one-page PDF with `text` on it (no extra libraries needed)."""
    stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 200] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>stream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def test_return_pdf_checks(tmp_path):
    good = tmp_path / "good.pdf"
    good.write_bytes(tiny_pdf("PAN ABCDE1234F Ack 592347737712920"))
    assert check_return_pdf(good, "ABCDE1234F", "592347737712920") == {"pages": 1}
    with pytest.raises(CheckFailed, match="acknowledgement"):
        check_return_pdf(good, "ABCDE1234F", "111111111111111")
    with pytest.raises(CheckFailed, match="PAN"):
        check_return_pdf(good, "ZZZZZ9999Z", "592347737712920")
    junk = tmp_path / "junk.pdf"
    junk.write_bytes(b"<html>not a pdf</html>")
    with pytest.raises(CheckFailed):
        check_return_pdf(junk, "ABCDE1234F", "592347737712920")


def test_return_json_checks(tmp_path):
    data = {"pan": "ABCDE1234F", "ack_no": "592347737712920", "assessment_year": "2026-27"}
    p = write(tmp_path, data)
    assert check_return_json(p, "ABCDE1234F", "592347737712920", "2026-27")["ack_no"] == "592347737712920"
    with pytest.raises(CheckFailed, match="ack_no"):
        check_return_json(p, "ABCDE1234F", "999", "2026-27")
    with pytest.raises(CheckFailed, match="assessment_year"):
        check_return_json(p, "ABCDE1234F", "592347737712920", "2025-26")


def test_store_versioned(tmp_path):
    media = tmp_path / "media"
    final = storage.return_path(media, "ABCDE1234F", "2026-27", "receipt", "ITR-1", "123")
    assert final.name == "ITR-V_123.pdf" and final.parent.name == "AY2026-27"

    def put(content):
        src = tmp_path / "incoming"
        src.write_bytes(content)
        return storage.store_versioned(src, final, media)

    p1, same1 = put(b"version one")
    p2, same2 = put(b"version one")          # identical: nothing written
    p3, same3 = put(b"version two (revised)")  # changed: new version, old kept
    p4, same4 = put(b"version one")          # matches an older version: still unchanged
    assert (same1, same2, same3, same4) == (False, True, False, True)
    assert p1 == p2 == p4 == final and p3.name == "ITR-V_123_v2.pdf"
    assert sorted(f.name for f in final.parent.iterdir()) == ["ITR-V_123.pdf", "ITR-V_123_v2.pdf"]
    assert final.read_bytes() == b"version one"


def test_ais_identical_fetch_not_stored_twice(tmp_path):
    media = tmp_path / "media"
    for i in range(2):
        src = tmp_path / "incoming"
        src.write_text(json.dumps(GOOD))
        from datetime import datetime, timedelta
        path, unchanged = storage.store_versioned(
            src, storage.ais_path(media, "ABCDE1234F", "2025-26", datetime(2026, 1, 1) + timedelta(hours=i)),
            media, family_glob="AIS_*.json")
        assert unchanged == (i == 1)
    assert len(list((media / "ABCDE1234F" / "FY2025-26").iterdir())) == 1
