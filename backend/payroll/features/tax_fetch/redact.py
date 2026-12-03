"""Hide personal data before any page text leaves the machine for the LLM."""

import re

_PATTERNS = [
    (re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b"), "[PAN]"),
    (re.compile(r"\b[A-Z]{2}X{3,}[0-9A-Z]{2,3}\b"), "[PAN]"),                 # masked PAN, e.g. ABXXXXX34F
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "[EMAIL]"),
    # Aadhaar: 12 digits, grouped or not, and the masked forms the portal shows (XXXX XXXX 1234).
    (re.compile(r"\b(?:[Xx*]{4}[ -]?){2}\d{4}\b"), "[AADHAAR]"),
    (re.compile(r"\b\d{4}[ -]\d{4}[ -]\d{4}\b"), "[AADHAAR]"),
    (re.compile(r"\b\d{12}\b"), "[AADHAAR]"),
    (re.compile(r"(?:₹|Rs\.?|INR)\s?[\d,]+(?:\.\d+)?", re.I), "[AMOUNT]"),
    (re.compile(r"\b\d{1,3}(?:,\d{2,3})+(?:\.\d+)?\b"), "[AMOUNT]"),          # 19,23,000 / 1,923,000
    (re.compile(r"\b(?:X{4,}\d{2,4}|\d{10,})\b"), "[NUMBER]"),                # phones, ack numbers
    (re.compile(r"\b\d{5,9}\b"), "[NUMBER]"),
]


def redact(text, extra=()):
    """Replace PANs, amounts, long numbers, emails and the given names/strings."""
    for value in sorted({v for v in extra if v and len(v) >= 3}, key=len, reverse=True):
        text = re.sub(re.escape(value), "[NAME]", text, flags=re.I)
        for part in value.split():
            if len(part) >= 3:
                text = re.sub(rf"\b{re.escape(part)}\b", "[NAME]", text, flags=re.I)
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


# Identity markers the guard refuses to let reach the LLM: a real PAN, an email, an Aadhaar, and
# the taxpayer's own name/PAN (passed in `sensitive`). Amounts and bare numbers are redacted by
# redact() but are not identity, so the guard does not trip on them.
_PII_SCAN = [
    (re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b"), "PAN"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "email"),
    (re.compile(r"\b\d{4}[ -]?\d{4}[ -]?\d{4}\b"), "Aadhaar"),
    (re.compile(r"\b\d{12}\b"), "Aadhaar"),
]


def scan_for_pii(text, sensitive=()):
    """Personal-data markers found in `text`, as a sorted list of kinds; empty means clean.

    Used by the LLM-payload guard (and its test) as a last check that redact() left nothing
    identifying before anything is sent to the model."""
    found = set()
    for pattern, kind in _PII_SCAN:
        if pattern.search(text):
            found.add(kind)
    for value in sensitive:
        value = (value or "").strip()
        if len(value) >= 3 and re.search(re.escape(value), text, re.I):
            found.add("identity")
            continue
        if any(len(p) >= 3 and re.search(rf"\b{re.escape(p)}\b", text, re.I) for p in value.split()):
            found.add("identity")
    return sorted(found)
