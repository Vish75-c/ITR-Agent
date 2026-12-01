"""
Find the assessee's date of birth (or date of incorporation) so locked
downloads can be opened without the user typing it.

Everything here returns DOB as DDMMYYYY (the format the IT department uses in
file passwords) or None.
"""
import json
import re
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

# Keys (lower-case, letters/digits only) that hold a DOB / DOI.
EXACT_KEYS = {
    'dob', 'dateofbirth', 'birthdate', 'dtofbirth', 'dobdate', 'dobdt',
    'doi', 'dateofincorporation', 'incorporationdate', 'dobdoi', 'dobordoi',
    'dateofbirthincorporation', 'dateofbirthorincorporation',
}

MONTHS = {m: i for i, m in enumerate(
    ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'], start=1)}


def _fmt(y: int, m: int, d: int):
    try:
        dt = datetime(y, m, d)
    except ValueError:
        return None
    if not (1900 <= dt.year <= datetime.now().year):
        return None
    return dt.strftime('%d%m%Y')


def normalize_date(value):
    """Turn many date shapes into DDMMYYYY, or None if it isn't a date."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        # Epoch milliseconds / seconds.
        ts = value / 1000 if value > 1e11 else value
        if ts < -2.3e9 or ts > 4e9:
            return None
        dt = datetime.fromtimestamp(ts, IST)
        return _fmt(dt.year, dt.month, dt.day)
    s = str(value).strip()
    if not s:
        return None
    if re.fullmatch(r'-?\d{9,13}', s):
        return normalize_date(int(s))
    # 1988-09-02 or 1988-09-02T00:00:00...
    m = re.match(r'^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:$|[T ])', s)
    if m:
        return _fmt(int(m[1]), int(m[2]), int(m[3]))
    # 02/09/1988, 02-09-1988, 02.09.1988
    m = re.fullmatch(r'(\d{1,2})[-/. ](\d{1,2})[-/. ](\d{4})', s)
    if m:
        return _fmt(int(m[3]), int(m[2]), int(m[1]))
    # 02-Sep-1988, 02 September 1988
    m = re.fullmatch(r'(\d{1,2})[-/ ]([A-Za-z]{3,9})[-/ ,]+(\d{4})', s)
    if m and m[2][:3].lower() in MONTHS:
        return _fmt(int(m[3]), MONTHS[m[2][:3].lower()], int(m[1]))
    # 02091988 (DDMMYYYY) or 19880902 (YYYYMMDD)
    if re.fullmatch(r'\d{8}', s):
        if s[:2] in ('19', '20') and int(s[4:6]) <= 12:
            alt = _fmt(int(s[:4]), int(s[4:6]), int(s[6:]))
            if alt:
                return alt
        return _fmt(int(s[4:]), int(s[2:4]), int(s[:2]))
    return None


def _norm_key(k) -> str:
    return re.sub(r'[^a-z0-9]', '', str(k).lower())


def _walk(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield k, v
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def find_dob(obj):
    """Search a parsed JSON object for a DOB/DOI field."""
    pairs = list(_walk(obj))
    # Pass 1: exact key names. Pass 2: any key mentioning dob / birth.
    for k, v in pairs:
        if _norm_key(k) in EXACT_KEYS:
            d = normalize_date(v)
            if d:
                return d
    for k, v in pairs:
        nk = _norm_key(k)
        if ('dob' in nk or 'birth' in nk) and not isinstance(v, (dict, list)):
            d = normalize_date(v)
            if d:
                return d
    return None


def find_dob_in_text(text: str):
    """Find 'Date of Birth: 02-Sep-1988' style text on a rendered page."""
    if not text:
        return None
    pat = re.compile(
        r'Date\s+of\s+(?:Birth|Incorporation)(?:\s*/\s*(?:Birth|Incorporation|Formation))?'
        r'[^0-9A-Za-z]{0,40}'
        r'(\d{1,2}[-/. ](?:\d{1,2}|[A-Za-z]{3,9})[-/. ,]+\d{4}|\d{4}-\d{2}-\d{2})',
        re.I,
    )
    for m in pat.finditer(text):
        d = normalize_date(m.group(1))
        if d:
            return d
    return None


def find_dob_in_json_text(raw: str):
    try:
        return find_dob(json.loads(raw))
    except (ValueError, TypeError):
        return None
