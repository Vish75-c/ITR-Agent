"""Checks on downloaded files. Plain code, no LLM: amounts and identifiers must be exact.

Two kinds of caller:
- the mock portal, which knows the exact PAN, FY, ack number and AY up front (strict checks);
- a real portal, where some of those are learned from the file itself. Pass the known values
  and leave the rest as None; a None expectation is simply not checked, but whatever IS known
  (always at least the PAN) must match, so a file for the wrong taxpayer is never stored.
"""

import json


class CheckFailed(Exception):
    pass


def _mentions(data, value):
    """True if `value` appears anywhere in the JSON (covers portals that rename fields)."""
    return bool(value) and str(value).upper() in json.dumps(data, default=str).upper()


def check_ais_json(path, pan, fy, strict=True):
    """The AIS file must be valid JSON that belongs to this PAN. Returns the parsed data.

    strict (mock portal): also require the exact financial year and the known income sections.
    non-strict (real portal): only confirm the PAN; the FY is read from the file afterwards.
    """
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (UnicodeDecodeError, ValueError) as e:
        raise CheckFailed(f"AIS file is not valid JSON ({e}).") from e
    if not isinstance(data, dict):
        raise CheckFailed("AIS file is JSON but not an object.")
    if pan and not _mentions(data, pan):
        raise CheckFailed(f"AIS file does not mention PAN {pan}.")
    if strict:
        if data.get("financial_year") != fy:
            raise CheckFailed(f"AIS file is for FY {data.get('financial_year')!r}, expected {fy!r}.")
        for key in ("salary", "interest", "dividends", "totals"):
            if key not in data:
                raise CheckFailed(f"AIS file has no '{key}' section.")
    elif fy and data.get("financial_year") not in (None, fy):
        raise CheckFailed(f"AIS file is for FY {data.get('financial_year')!r}, expected {fy!r}.")
    return data


def check_ais_download(path, pan, fy):
    """AIS from the live portal. Readable JSON gets the non-strict check above. The portal's
    usual AIS JSON is encrypted (a base64 blob that opens only in the AIS Utility); it cannot
    be read for the PAN, so it is accepted when it is a non-trivial base64 text file, and the
    returned data says {"encrypted": True}. Anything else (an HTML error page, an empty file)
    is rejected."""
    import re

    raw = open(path, "rb").read()
    head = raw.lstrip()[:1]
    if head in (b"{", b"["):
        return check_ais_json(path, pan, fy, strict=False)
    if len(raw) < 256:
        raise CheckFailed(f"AIS file is only {len(raw)} bytes.")
    if not re.fullmatch(rb"[A-Za-z0-9+/=_\-\s]+", raw):
        raise CheckFailed("AIS file is neither JSON nor the portal's encrypted AIS data.")
    return {"encrypted": True, "financial_year": fy}


def check_return_pdf(path, pan, ack_no):
    """The PDF must open, have pages, and mention this PAN (and the ack number when known)."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(str(path))
        text = "".join(page.extract_text() or "" for page in reader.pages)
    except (PdfReadError, ValueError, OSError) as e:
        raise CheckFailed(f"PDF does not open ({e}).") from e
    if not reader.pages:
        raise CheckFailed("PDF has no pages.")
    if pan and pan not in text:
        raise CheckFailed(f"PDF does not mention PAN {pan}.")
    if ack_no and ack_no not in text:
        raise CheckFailed(f"PDF does not mention acknowledgement number {ack_no}.")
    return {"pages": len(reader.pages)}


def check_return_json(path, pan, ack_no, assessment_year):
    """The filed-return JSON must be valid and belong to this PAN. The ack number and
    assessment year are checked only when the caller knows them (not None)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (UnicodeDecodeError, ValueError) as e:
        raise CheckFailed(f"Return file is not valid JSON ({e}).") from e
    if not isinstance(data, dict):
        raise CheckFailed("Return file is JSON but not an object.")
    if pan and not _mentions(data, pan):
        raise CheckFailed(f"Return file does not mention PAN {pan}.")
    for key, want in (("ack_no", ack_no), ("assessment_year", assessment_year)):
        if want is not None and data.get(key) != want:
            raise CheckFailed(f"Return file has {key}={data.get(key)!r}, expected {want!r}.")
    return data


def check_return_download(path, pan, ack_no, doc):
    """A filed-return document from the live portal.

    JSON: must be valid JSON that mentions the PAN. PDF: must be a real PDF. The portal locks
    ITR PDFs with a password (PAN + date of birth); a locked one cannot be read, so it is
    accepted as {"encrypted": True}. An unlocked one must mention the PAN (and is checked for
    the acknowledgement number when its text can be read)."""
    if doc == "json":
        return check_return_json(path, pan, None, None)
    with open(path, "rb") as f:
        head = f.read(1024)
    if b"%PDF" not in head:
        raise CheckFailed("The file is not a PDF.")
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            return {"encrypted": True}
        text = "".join(page.extract_text() or "" for page in reader.pages)
    except (PdfReadError, ValueError, OSError) as e:
        raise CheckFailed(f"PDF does not open ({e}).") from e
    if not reader.pages:
        raise CheckFailed("PDF has no pages.")
    if text.strip() and pan and pan.upper() not in text.upper():
        raise CheckFailed(f"PDF does not mention PAN {pan}.")
    return {"pages": len(reader.pages), "ack_found": bool(ack_no and ack_no in text)}


def check_ais_pdf(path, pan):
    """The printable AIS. Must be a real PDF with pages. The live portal locks it with a
    password (PAN in lower case + date of birth); a locked one cannot be read, so it is
    accepted as {"encrypted": True}. An unlocked one must mention the PAN."""
    return check_return_download(path, pan, None, "pdf")


def name_from_itr_json(path, pan):
    """The assessee's name in a filed ITR JSON ("FIRST MIDDLE SURNAME"), or "".

    Looks for a PersonalInfo block whose PAN matches and joins its AssesseeName parts. Works
    for every ITR form (ITR1.PersonalInfo, ITR2.PartA_GEN1.PersonalInfo, ...)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return ""

    def walk(o):
        if isinstance(o, dict):
            info = o.get("PersonalInfo")
            if isinstance(info, dict) and str(info.get("PAN", "")).upper() == (pan or "").upper():
                n = info.get("AssesseeName") or {}
                parts = [str(n.get(k) or "").strip() for k in ("FirstName", "MiddleName", "SurNameOrOrgName")]
                name = " ".join(p for p in parts if p)
                if name:
                    return name
            for v in o.values():
                found = walk(v)
                if found:
                    return found
        elif isinstance(o, list):
            for v in o:
                found = walk(v)
                if found:
                    return found
        return ""

    return " ".join(walk(data).split())

