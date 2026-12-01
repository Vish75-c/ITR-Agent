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
