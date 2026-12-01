"""Files the portal hands out: AIS PDF, filed ITR PDF, ITR-V receipt PDF, filed return JSON.

All PDFs carry "TaxDesk (mock)" branding and say they are practice documents.
The PAN and acknowledgement number are printed as plain text so a checker can
read them back out of the PDF.
"""

import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

BRAND = colors.HexColor("#0f5c63")


def inr(n):
    """Indian digit grouping: 1234567 -> 12,34,567."""
    s = str(int(n))
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ",".join(groups) + "," + tail


def _table(header, rows, widths):
    data = [header] + (rows or [["No entries"] + [""] * (len(header) - 1)])
    t = Table(data, colWidths=widths, hAlign="LEFT")
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), BRAND),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("ALIGN", (1, 1), (-1, -1), "RIGHT"),
        ("ALIGN", (1, 0), (-1, 0), "RIGHT"),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#c8d0d8")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f6f8")]),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return t


def render_ais_pdf(ais):
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm,
                            title=f"AIS {ais['pan']} FY {ais['financial_year']}", author="TaxDesk (mock)", invariant=1)
    st = getSampleStyleSheet()
    h = st["Heading2"]
    h.textColor = BRAND
    story = [
        Paragraph("TaxDesk (mock) - Annual Information Statement", st["Title"]),
        Paragraph("Practice document for a college project. Not issued by any government.", st["Italic"]),
        Spacer(1, 6),
        _table(["Field", "Value"], [
            ["PAN", ais["pan"]], ["Name", ais["name"]],
            ["Financial year", ais["financial_year"]], ["Assessment year", ais["assessment_year"]],
            ["Generated on", ais["generated_on"]],
        ], [60 * mm, 100 * mm]),
        Spacer(1, 10),
        Paragraph("Salary (TDS)", h),
        _table(["Employer (TAN)", "Gross salary", "TDS"],
               [[f"{r['employer_name']} ({r['employer_tan']})", inr(r["gross_salary"]), inr(r["tds"])]
                for r in ais["salary"]], [95 * mm, 35 * mm, 35 * mm]),
        Paragraph("Interest", h),
        _table(["Bank / account", "Amount", "TDS"],
               [[f"{r['bank']} - {r['account_type']}", inr(r["amount"]), inr(r["tds"])]
                for r in ais["interest"]], [95 * mm, 35 * mm, 35 * mm]),
        Paragraph("Dividends", h),
        _table(["Company", "Amount", "TDS"],
               [[r["company"], inr(r["amount"]), inr(r["tds"])] for r in ais["dividends"]],
               [95 * mm, 35 * mm, 35 * mm]),
        Paragraph("Totals", h),
        _table(["Category", "Amount"], [
            ["Salary", inr(ais["totals"]["salary"])], ["Interest", inr(ais["totals"]["interest"])],
            ["Dividends", inr(ais["totals"]["dividends"])], ["Total TDS", inr(ais["totals"]["tds"])],
        ], [95 * mm, 35 * mm]),
    ]
    doc.build(story)
    return buf.getvalue()


# --------------------------------------------------------------- filed returns

STANDARD_DEDUCTION = 75000


def fy_for(ay):
    start = int(ay[:4]) - 1
    return f"{start}-{str(start + 1)[2:]}"


def filed_return_data(taxpayer, ret):
    """The filed return as structured data (what "Download JSON" gives)."""
    fy = fy_for(ret["assessment_year"])
    ais = taxpayer["ais"].get(fy, {})
    totals = ais.get("totals", {})
    return {
        "pan": taxpayer["pan"],
        "name": taxpayer["name"],
        "assessment_year": ret["assessment_year"],
        "financial_year": fy,
        "itr_form": ret["itr_form"],
        "filing_type": ret["filing_type"],
        "filing_date": ret["filing_date"],
        "ack_no": ret["ack_no"],
        "status": ret["status"],
        "income": {
            "salary": totals.get("salary", 0),
            "standard_deduction": STANDARD_DEDUCTION,
            "interest": totals.get("interest", 0),
            "dividends": totals.get("dividends", 0),
            "gross_total_income": ret["gross_total_income"],
        },
        "employers": [{"tan": s["employer_tan"], "name": s["employer_name"]} for s in ais.get("salary", [])],
        "tax": {
            "total_tax_liability": ret["total_tax_liability"],
            "taxes_paid": ret["taxes_paid"],
            "refund": ret["refund"],
            "tax_payable": ret["tax_payable"],
        },
    }


def _doc(buf, title):
    return SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                             topMargin=16 * mm, bottomMargin=16 * mm, title=title, author="TaxDesk (mock)", invariant=1)


def render_itr_form_pdf(data):
    """The filed return ("Download Form")."""
    buf = io.BytesIO()
    st = getSampleStyleSheet()
    h = st["Heading2"]
    h.textColor = BRAND
    inc, tax = data["income"], data["tax"]
    story = [
        Paragraph(f"TaxDesk (mock) - {data['itr_form']} (filed return)", st["Title"]),
        Paragraph("Practice document for a college project. Not issued by any government.", st["Italic"]),
        Spacer(1, 6),
        _table(["Field", "Value"], [
            ["PAN", data["pan"]], ["Name", data["name"]],
            ["Assessment year", data["assessment_year"]], ["Financial year", data["financial_year"]],
            ["Form", data["itr_form"]], ["Filing type", data["filing_type"]],
            ["Filed on", data["filing_date"]], ["Acknowledgement no.", data["ack_no"]],
        ], [60 * mm, 100 * mm]),
        Paragraph("Income", h),
        _table(["Head", "Amount"], [
            ["Salary", inr(inc["salary"])], ["Less: standard deduction", inr(inc["standard_deduction"])],
            ["Interest", inr(inc["interest"])], ["Dividends", inr(inc["dividends"])],
            ["Gross total income", inr(inc["gross_total_income"])],
        ], [95 * mm, 35 * mm]),
        Paragraph("Tax", h),
        _table(["Item", "Amount"], [
            ["Total tax liability", inr(tax["total_tax_liability"])], ["Taxes paid (TDS)", inr(tax["taxes_paid"])],
            ["Refund", inr(tax["refund"])], ["Tax payable", inr(tax["tax_payable"])],
        ], [95 * mm, 35 * mm]),
    ]
    _doc(buf, f"{data['itr_form']} {data['pan']} AY {data['assessment_year']}").build(story)
    return buf.getvalue()


def render_itr_v_pdf(data):
    """The acknowledgement receipt ("Download Receipt")."""
    buf = io.BytesIO()
    st = getSampleStyleSheet()
    story = [
        Paragraph("TaxDesk (mock) - ITR-V Acknowledgement", st["Title"]),
        Paragraph("Practice document for a college project. Not issued by any government.", st["Italic"]),
        Spacer(1, 8),
        Paragraph(f"Your return for assessment year {data['assessment_year']} has been received.", st["Normal"]),
        Spacer(1, 8),
        _table(["Field", "Value"], [
            ["Acknowledgement no.", data["ack_no"]], ["PAN", data["pan"]], ["Name", data["name"]],
            ["Assessment year", data["assessment_year"]], ["Form", data["itr_form"]],
            ["Filing type", data["filing_type"]], ["Filed on", data["filing_date"]],
            ["Gross total income", inr(data["income"]["gross_total_income"])],
            ["Taxes paid", inr(data["tax"]["taxes_paid"])], ["Refund", inr(data["tax"]["refund"])],
            ["Status", data["status"]],
        ], [60 * mm, 100 * mm]),
    ]
    _doc(buf, f"ITR-V {data['ack_no']}").build(story)
    return buf.getvalue()
