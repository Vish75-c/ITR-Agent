"""A readable PDF of a filed income-tax return, built from its ITR JSON.

The portal's own "Download Form" PDF takes ~75-90 s to produce (and is ~25 MB); the ITR JSON
(~1 s) holds the same return. render_itr_pdf() lays that JSON out as a document in ~1-3 s,
with no network and no browser:

  - a header with the ITR form, assessment year, acknowledgement number, filing date, name, PAN
  - one section per part of the return, in the order the JSON gives (the form's own order),
    with known parts titled ("Schedule S - Income from salaries", "Part B-TTI - ...")
  - nested groups as indented sub-headings; field names made readable
    ("GrossTotalIncome" -> "Gross total income", "DeemedIncomeUs115JC" -> "Deemed income u/s 115JC")
  - lists (TDS entries, Schedule 112A sales, ...) as tables whose header repeats on every page
  - amounts with Indian digit grouping; Y/N flags as Yes/No
  - empty fields and zero amounts left out, so only what was actually filed is printed

It works for every ITR form (1-7) and year without per-form code: anything not recognised is
still printed, labelled from its field name. Every page says the document was generated from
the JSON and is not the portal's copy; the official proof of filing stays the ITR-V receipt.
"""

import io
import re
from datetime import datetime
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import CondPageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

INK = colors.HexColor("#1f2933")
MUTED = colors.HexColor("#5f6b76")
BRAND = colors.HexColor("#0f5c63")
RULE = colors.HexColor("#d9dee3")
BAND = colors.HexColor("#eef3f4")

NOTICE = ("Generated from the ITR JSON downloaded from the Income Tax e-Filing portal. "
          "Not the portal's copy of the return; the ITR-V receipt is the official acknowledgement.")

# Parts of the return, by JSON key (any ITR form); unknown keys are titled from their name.
SECTION_TITLES = {
    "CreationInfo": "Creation information",
    "PartA_GEN1": "Part A - General: personal information and filing status",
    "PartA_GEN2": "Part A - General (continued)",
    "PersonalInfo": "Personal information",
    "FilingStatus": "Filing status",
    "PARTA_BS": "Part A - Balance sheet",
    "PartA_BS": "Part A - Balance sheet",
    "TradingAccount": "Part A - Trading account",
    "PARTA_PL": "Part A - Profit and loss account",
    "PartA_PL": "Part A - Profit and loss account",
    "PARTA_OI": "Part A - Other information",
    "PARTA_QD": "Part A - Quantitative details",
    "ScheduleS": "Schedule S - Income from salaries",
    "ScheduleHP": "Schedule HP - Income from house property",
    "ITR3ScheduleBP": "Schedule BP - Income from business or profession",
    "ScheduleBP": "Schedule BP - Income from business or profession",
    "ScheduleCGFor23": "Schedule CG - Capital gains",
    "ScheduleCG": "Schedule CG - Capital gains",
    "Schedule112A": "Schedule 112A - Long-term gains on listed equity (STT paid)",
    "Schedule115AD": "Schedule 115AD - Long-term gains (foreign institutional investors)",
    "ScheduleVDA": "Schedule VDA - Virtual digital assets",
    "ScheduleOS": "Schedule OS - Income from other sources",
    "ScheduleCYLA": "Schedule CYLA - Set-off of current-year losses",
    "ScheduleBFLA": "Schedule BFLA - Set-off of brought-forward losses",
    "ScheduleCFL": "Schedule CFL - Losses carried forward",
    "ITR3ScheduleUD": "Schedule UD - Unabsorbed depreciation",
    "ScheduleUD": "Schedule UD - Unabsorbed depreciation",
    "ScheduleICDS": "Schedule ICDS - Income computation disclosure standards",
    "Schedule10AA": "Schedule 10AA - Deduction u/s 10AA",
    "ScheduleVIA": "Schedule VI-A - Deductions",
    "Schedule80G": "Schedule 80G - Donations",
    "Schedule80GGA": "Schedule 80GGA - Donations for scientific research",
    "Schedule80GGC": "Schedule 80GGC - Contributions to political parties",
    "Schedule80D": "Schedule 80D - Health insurance",
    "Schedule80DD": "Schedule 80DD - Maintenance of a disabled dependant",
    "Schedule80U": "Schedule 80U - Person with a disability",
    "Schedule80E": "Schedule 80E - Interest on education loan",
    "Schedule80EE": "Schedule 80EE - Interest on home loan",
    "Schedule80EEA": "Schedule 80EEA - Interest on home loan",
    "Schedule80EEB": "Schedule 80EEB - Interest on electric-vehicle loan",
    "Schedule80C": "Schedule 80C - Deductions",
    "ScheduleAMT": "Schedule AMT - Alternate minimum tax",
    "ScheduleAMTC": "Schedule AMTC - AMT credit",
    "ScheduleSPI": "Schedule SPI - Income of spouse, minor child and others",
    "ScheduleSI": "Schedule SI - Income taxed at special rates",
    "ScheduleEI": "Schedule EI - Exempt income",
    "SchedulePTI": "Schedule PTI - Pass-through income",
    "ScheduleTPSA": "Schedule TPSA - Secondary adjustment to transfer price",
    "ScheduleFSI": "Schedule FSI - Income from outside India",
    "ScheduleTR1": "Schedule TR - Tax relief for tax paid outside India",
    "ScheduleTR": "Schedule TR - Tax relief for tax paid outside India",
    "ScheduleFA": "Schedule FA - Foreign assets",
    "Schedule5A": "Schedule 5A - Income under Portuguese Civil Code",
    "ScheduleAL": "Schedule AL - Assets and liabilities",
    "ScheduleGST": "Schedule GST - Turnover reported for GST",
    "PartB-TI": "Part B-TI - Computation of total income",
    "PartB_TI": "Part B-TI - Computation of total income",
    "PartB_TTI": "Part B-TTI - Computation of tax liability",
    "PartB_ATI": "Part B-ATI - Updated return: computation of total income and tax",
    "PartB-TTI": "Part B-TTI - Computation of tax liability",
    "ScheduleIT": "Schedule IT - Advance tax and self-assessment tax paid",
    "ScheduleTDS1": "Schedule TDS1 - TDS on salary",
    "ScheduleTDS2": "Schedule TDS2 - TDS on income other than salary",
    "ScheduleTDS3": "Schedule TDS3 - TDS on rent (Form 26QC)",
    "ScheduleTCS": "Schedule TCS - Tax collected at source",
    "ITR1_IncomeDeductions": "Income and deductions",
    "ITR1_TaxComputation": "Tax computation",
    "ITR4_IncomeDeductions": "Income and deductions",
    "ITR4_TaxComputation": "Tax computation",
    "IncomeDeductions": "Income and deductions",
    "TaxComputation": "Tax computation",
    "TaxPaid": "Taxes paid",
    "Refund": "Refund",
    "TDSonSalaries": "TDS on salary",
    "TDSonOthThanSals": "TDS on income other than salary",
    "TaxPayments": "Advance tax and self-assessment tax paid",
    "Verification": "Verification",
}

# Abbreviations used in ITR JSON field names.
WORDS = {
    "tot": "total", "inc": "income", "incm": "income", "ded": "deduction", "deds": "deductions",
    "amt": "amount", "amnt": "amount", "dtl": "details", "dtls": "details", "sch": "schedule",
    "fwd": "forward", "bal": "balance", "prev": "previous", "prv": "previous", "yr": "year",
    "yrs": "years", "cap": "capital", "prof": "profession", "bus": "business", "intrst": "interest",
    "int": "interest", "und": "under", "frm": "from", "oth": "other", "othr": "other",
    "sal": "salary", "sals": "salaries", "recd": "received", "rcvd": "received", "exmpt": "exempt",
    "exmp": "exempt", "agri": "agricultural", "liab": "liability", "pymt": "payment",
    "pay": "payable", "desc": "description", "no": "no.", "num": "number", "spl": "special",
    "assessee": "assessee", "ver": "verification", "dt": "date", "qty": "quantity",
    "acq": "acquisition", "acquisn": "acquisition", "fmv": "FMV", "consid": "consideration",
    "sec": "section", "addl": "additional", "adj": "adjustment", "aggr": "aggregate",
    "comp": "computation", "chrg": "chargeable", "cy": "current year", "py": "previous year",
    "ltcg": "LTCG", "stcg": "STCG", "isin": "ISIN", "pan": "PAN", "tan": "TAN", "ifsc": "IFSC",
    "bfla": "BFLA", "cyla": "CYLA", "os": "other sources", "hp": "house property", "ti": "total income",
    "tti": "total tax", "us": "u/s", "rs": "Rs.", "dob": "date of birth", "addtnl": "additional",
    "srl": "serial", "sl": "serial", "chaln": "challan", "chln": "challan", "dep": "deposit",
    "bsr": "BSR", "nri": "NRI", "huf": "HUF", "stt": "STT", "mf": "MF", "fii": "FII", "fpi": "FPI",
    "dtaa": "DTAA", "ay": "AY", "fy": "FY", "gst": "GST", "gstin": "GSTIN", "cin": "CIN",
    "flg": "flag", "orig": "original", "ret": "return", "res": "residential", "rep": "representative",
    "eq": "equity", "shr": "share", "pr": "previous", "excl": "excluding", "indx": "indexation",
    "ack": "acknowledgement",
}
# Numbers that are identifiers or codes, not amounts (no digit grouping).
PLAIN_NUMBER_RE = re.compile(r"(no|code|pin|mobile|phone|year|yr|ack|sec|section|num|number|"
                             r"count|days|percent|rate|ver|version|aadhaar|isd|std|zip)$", re.I)
PLAIN_NUMBER_ANY = re.compile(r"(pin|mobile|phone|aadhaar|ackno|acknowledg|isin|accountno)", re.I)
TOKEN_RE = re.compile(r"[A-Z]{2,}(?=[A-Z][a-z]|\d|$|_|-)|[A-Z]?[a-z]+|\d+[A-Z]*?(?=[A-Z][a-z]|\d|$|[_-])|\d+|[A-Z]")


def inr(n):
    """Indian digit grouping: 1234567 -> 12,34,567 (decimals kept, sign kept)."""
    neg = n < 0
    whole, _, frac = f"{abs(n)}".partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups) + "," + tail
    out = whole + (f".{frac}" if frac and frac.strip("0") else "")
    return ("-" if neg else "") + out


def label(key):
    """'GrossTotalIncome' -> 'Gross total income'; 'DeemedIncomeUs115JC' -> 'Deemed income u/s 115JC'."""
    key = str(key)
    if key in SECTION_TITLES:
        return SECTION_TITLES[key]
    if re.search(r"(Mobile|Email|Address|Phone)\w*Sec$", key):    # MobileNoSec: the secondary one
        return label(key[:-3]) + " (secondary)"
    words = []
    # "TDSonSalary", "EquityMFonSTT": a lower-case joining word right after an acronym.
    key = re.sub(r"([A-Z]{2,})(on|of|for|in|to|and)(?=[A-Z])", r"\1_\2_", key)
    for tok in TOKEN_RE.findall(key.replace("-", "_")):
        low = tok.lower()
        if low in WORDS:
            words.append(WORDS[low])
        elif tok.isupper() or any(c.isdigit() for c in tok):
            words.append(tok)                   # acronyms (TDS, GST), parts (B) and sections (115JC)
        else:
            words.append(low)
    text = " ".join(words) or key
    return text[:1].upper() + text[1:]


def is_empty(value):
    if value is None or value == "" or value == [] or value == {}:
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)) and value == 0:
        return True
    if isinstance(value, dict):
        return all(is_empty(v) for v in value.values())
    if isinstance(value, list):
        return all(is_empty(v) for v in value)
    return False


def fmt(key, value):
    """A value as printed text."""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (int, float)):
        k = str(key)
        if PLAIN_NUMBER_RE.search(k) or PLAIN_NUMBER_ANY.search(k):
            return str(value)
        return inr(value)
    text = str(value)
    if text in ("Y", "N") and not str(key).lower().endswith(("code", "name")):
        return "Yes" if text == "Y" else "No"
    return text


# ------------------------------------------------------------------ reading the return

def unwrap(data):
    """(form name, body dict) for the official {"ITR": {"ITR3": {...}}} shape, or (None, data)."""
    if isinstance(data, dict) and isinstance(data.get("ITR"), dict) and len(data["ITR"]) == 1:
        form, body = next(iter(data["ITR"].items()))
        if isinstance(body, dict):
            return form, body
    return None, data


def _find(o, key):
    """First value under `key` anywhere in o (depth first)."""
    if isinstance(o, dict):
        if key in o:
            return o[key]
        for v in o.values():
            hit = _find(v, key)
            if hit is not None:
                return hit
    elif isinstance(o, list):
        for v in o:
            hit = _find(v, key)
            if hit is not None:
                return hit
    return None


def _name(o):
    n = _find(o, "AssesseeName")
    if isinstance(n, dict):
        return " ".join(str(n[k]) for k in ("FirstName", "MiddleName", "SurNameOrOrgName") if n.get(k))
    if isinstance(n, str):
        return n
    return _find(o, "name") if isinstance(_find(o, "name"), str) else None


def _ay(raw):
    """'2026' -> '2026-27' (the JSON gives the AY's first year); '2026-27' stays."""
    raw = str(raw or "")
    return f"{raw}-{str(int(raw) + 1)[2:]}" if re.fullmatch(r"\d{4}", raw) else raw


def summary(data, ack_no=None, filing_date=None, itr_form=None, assessment_year=None):
    """Header facts from the JSON, overridden by what the portal's card said."""
    form, body = unwrap(data)
    form_info = next((v for k, v in body.items() if k.startswith("Form_") and isinstance(v, dict)), {})
    return {
        "itr_form": itr_form or (form and re.sub(r"^ITR(\d)", r"ITR-\1", form)) or body.get("itr_form") or "ITR",
        "assessment_year": assessment_year or _ay(form_info.get("AssessmentYear")) or body.get("assessment_year") or "",
        "ack_no": ack_no or body.get("ack_no") or "",
        "filing_date": filing_date or body.get("filing_date") or "",
        "name": _name(body) or "",
        "pan": _find(body, "PAN") or body.get("pan") or "",
    }


# ------------------------------------------------------------------ layout

_STYLES = {
    "title": ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=15, leading=19, textColor=INK),
    "meta": ParagraphStyle("meta", fontName="Helvetica", fontSize=9, leading=12, textColor=INK),
    "notice": ParagraphStyle("notice", fontName="Helvetica-Oblique", fontSize=7.5, leading=10, textColor=MUTED),
    "h1": ParagraphStyle("h1", fontName="Helvetica-Bold", fontSize=11, leading=14, textColor=BRAND,
                         spaceBefore=10, spaceAfter=4),
    "cell": ParagraphStyle("cell", fontName="Helvetica", fontSize=8, leading=10, textColor=INK),
    "small": ParagraphStyle("small", fontName="Helvetica", fontSize=6.5, leading=8, textColor=INK),
    "smallhead": ParagraphStyle("smallhead", fontName="Helvetica-Bold", fontSize=6.5, leading=8,
                                textColor=colors.white),
}
PAGE_W = A4[0] - 30 * mm          # usable width


def _p(text, style="cell"):
    return Paragraph(escape(str(text)), _STYLES[style])


def _is_flat(item):
    return isinstance(item, dict) and all(not isinstance(v, (dict, list)) for v in item.values())


def _list_table(key, items):
    """A list of flat records as one table (columns = fields that are filled in somewhere)."""
    cols = [k for k in dict.fromkeys(k for it in items for k in it) if any(not is_empty(it.get(k)) for it in items)]
    if not cols:
        return []
    small = len(cols) > 5 or len(items) > 40
    head_style, cell_style = ("smallhead", "small") if small else ("smallhead", "cell")
    rows = [[_p(label(c), head_style) for c in cols]]
    for it in items:
        row = []
        for c in cols:
            v = it.get(c)
            text = "" if is_empty(v) else fmt(c, v)
            row.append(_p(text, cell_style) if len(text) > 10 else text)
        rows.append(row)
    # Column widths by content length (text columns get more room), filling the page width.
    weight = [max(4, min(30, max(max((len(fmt(c, it.get(c))) for it in items[:300]), default=4),
                                 len(label(c)) // 2))) for c in cols]
    total = sum(weight)
    widths = [PAGE_W * w / total for w in weight]
    t = Table(rows, colWidths=widths, repeatRows=1, hAlign="LEFT")
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), BRAND),
        ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 1), (-1, -1), 6.5 if small else 8),
        ("LEADING", (0, 1), (-1, -1), 8 if small else 10),
        ("TEXTCOLOR", (0, 1), (-1, -1), INK),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, BAND]),
        ("LINEBELOW", (0, 0), (-1, -1), 0.25, RULE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 1.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 2.5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2.5),
    ]))
    return [t]


def _rows(key, value, depth, out_rows, flow):
    """Fill out_rows ([label, value, depth, is_heading]) for one field; lists of records are
    flushed into `flow` as their own tables."""
    if is_empty(value):
        return
    if isinstance(value, dict):
        out_rows.append([label(key), "", depth, True])
        for k, v in value.items():
            _rows(k, v, depth + 1, out_rows, flow)
    elif isinstance(value, list):
        if all(_is_flat(it) for it in value):
            _flush(out_rows, flow)
            flow.append(Paragraph(escape(f"{label(key)} ({len(value)})"),
                                  ParagraphStyle("lh", parent=_STYLES["cell"], fontName="Helvetica-Bold",
                                                 spaceBefore=4, spaceAfter=2, leftIndent=depth * 8)))
            flow.extend(_list_table(key, [it for it in value if not is_empty(it)]))
            flow.append(Spacer(1, 4))
        elif all(not isinstance(it, (dict, list)) for it in value):
            out_rows.append([label(key), ", ".join(fmt(key, it) for it in value if not is_empty(it)), depth, False])
        else:
            for i, it in enumerate(value, 1):
                _rows(f"{label(key)} - entry {i}", it, depth, out_rows, flow)
    else:
        out_rows.append([label(key), fmt(key, value), depth, False])


def _flush(out_rows, flow):
    """Turn the pending label/value rows into a two-column table."""
    if not out_rows:
        return
    data, style = [], [
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("LEADING", (0, 0), (-1, -1), 10),
        ("TEXTCOLOR", (0, 0), (-1, -1), INK),
        ("LINEBELOW", (0, 0), (-1, -1), 0.25, RULE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("TOPPADDING", (0, 0), (-1, -1), 1.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
    ]
    for i, (lab, val, depth, heading) in enumerate(out_rows):
        lab_cell = Paragraph(escape(lab), ParagraphStyle(
            f"l{depth}{heading}", parent=_STYLES["cell"], leftIndent=depth * 8,
            fontName="Helvetica-Bold" if heading else "Helvetica"))
        val_cell = _p(val) if len(val) > 40 else val
        data.append([lab_cell, val_cell])
        if heading:
            style.append(("BACKGROUND", (0, i), (-1, i), BAND))
    t = Table(data, colWidths=[PAGE_W * 0.64, PAGE_W * 0.36], hAlign="LEFT")
    t.setStyle(TableStyle(style))
    flow.append(t)
    out_rows.clear()


def _section(key, value):
    flow, rows = [], []
    if isinstance(value, dict):
        for k, v in value.items():
            _rows(k, v, 0, rows, flow)
    else:
        _rows(key, value, 0, rows, flow)
    _flush(rows, flow)
    if not flow:
        return []
    # A new page only when the heading would sit at the very bottom; long tables split across pages.
    return [CondPageBreak(35 * mm), Paragraph(escape(label(key)), _STYLES["h1"]), *flow]


def render_itr_pdf(data, *, ack_no=None, filing_date=None, itr_form=None, assessment_year=None,
                   generated_at=None):
    """ITR JSON (already parsed) -> PDF bytes. The keyword facts come from the portal's card and
    win over the JSON's own (the JSON has no acknowledgement number)."""
    info = summary(data, ack_no, filing_date, itr_form, assessment_year)
    _, body = unwrap(data)
    generated_at = generated_at or datetime.now()

    buf = io.BytesIO()
    title = f"{info['itr_form']} - Assessment Year {info['assessment_year']}".strip(" -")

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 6.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(15 * mm, 9 * mm, f"{title} - Ack. {info['ack_no']} - generated "
                                           f"{generated_at:%d %b %Y %H:%M} from the ITR JSON; not the portal's copy")
        canvas.drawRightString(A4[0] - 15 * mm, 9 * mm, f"Page {doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm,
                            bottomMargin=15 * mm, title=title, author="Generated from ITR JSON",
                            subject=f"Acknowledgement {info['ack_no']}")
    meta = [("Name", info["name"]), ("PAN", info["pan"]), ("Acknowledgement no.", info["ack_no"]),
            ("Filed on", info["filing_date"]), ("Form", info["itr_form"]),
            ("Assessment year", info["assessment_year"])]
    meta_table = Table([[_p(k, "meta"), _p(v, "meta")] for k, v in meta if v],
                       colWidths=[42 * mm, PAGE_W - 42 * mm], hAlign="LEFT")
    meta_table.setStyle(TableStyle([("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                                    ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                                    ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    story = [Paragraph(escape(title), _STYLES["title"]), Spacer(1, 4), meta_table, Spacer(1, 4),
             Paragraph(escape(NOTICE), _STYLES["notice"]), Spacer(1, 6)]

    skip = {"pan", "name", "ack_no", "filing_date", "itr_form", "assessment_year"} if body is data else set()
    # The return's own parts first; the software/creation details are technical, so they go last.
    last = [k for k in ("CreationInfo",) if k in body]
    for key in [k for k in body if k not in last] + last:
        value = body[key]
        if key in skip or (key.startswith("Form_") and isinstance(value, dict)):
            continue
        story += _section(key, value)
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
