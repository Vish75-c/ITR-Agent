"""The ITR PDF built from the filed return's JSON (itr_pdf.py)."""

import io

from pypdf import PdfReader

from payroll.features.tax_fetch.itr_pdf import NOTICE, fmt, inr, is_empty, label, render_itr_pdf, summary

# The official ITR JSON shape (trimmed): {"ITR": {"ITR1": {...}}}.
OFFICIAL = {"ITR": {"ITR1": {
    "CreationInfo": {"SWVersionNo": "1.0", "JSONCreationDate": "2026-07-01"},
    "Form_ITR1": {"FormName": "ITR-1", "AssessmentYear": "2026", "SchemaVer": "Ver1.0"},
    "PersonalInfo": {"AssesseeName": {"FirstName": "ASHA", "SurNameOrOrgName": "RAO"}, "PAN": "ABCDE1234F",
                     "Address": {"CityOrTownOrDistrict": "Pune", "PinCode": 411001, "MobileNo": 9876543210},
                     "DOB": "1990-01-01"},
    "FilingStatus": {"ReturnFileSec": 11, "OptOutNewTaxRegime": "N"},
    "ITR1_IncomeDeductions": {"GrossSalary": 1234567, "IncomeFromHP": 0, "GrossTotIncome": 1234567,
                              "DeductUndChapVIA": {"Section80C": 150000, "Section80D": 0}},
    "ITR1_TaxComputation": {"TotalTaxPayable": 98765, "Rebate87A": 0},
    "TDSonSalaries": {"TDSonSalary": [
        {"EmployerOrDeductorOrCollectDetl": {"TAN": "PNEA12345B"}, "IncChrgSal": 1234567, "TotalTDSSal": 98765},
    ], "TotalTDSonSalaries": 98765},
    "TaxPayments": {"TaxPayment": [{"BSRCode": "0510002", "DateDep": "2026-06-15", "SrlNoOfChaln": 12345,
                                    "Amt": 5000}] * 120, "TotalTaxPayments": 600000},
    "Verification": {"Declaration": {"AssesseeVerName": "ASHA RAO"}, "Place": "PUNE"},
}}}


def _text(pdf):
    reader = PdfReader(io.BytesIO(pdf))
    return reader, "\n".join(page.extract_text() for page in reader.pages)


def test_labels_are_readable():
    assert label("GrossTotalIncome") == "Gross total income"
    assert label("DeemedIncomeUs115JC") == "Deemed income u/s 115JC"
    assert label("Form10IEADate") == "Form 10IEA date"
    assert label("TDSonSalary") == "TDS on salary"
    assert label("MobileNoSec") == "Mobile no. (secondary)"
    assert label("PartB-TI") == "Part B-TI - Computation of total income"


def test_values_amounts_codes_and_flags():
    assert inr(1234567) == "12,34,567" and inr(-2001) == "-2,001" and inr(999) == "999"
    assert fmt("GrossSalary", 1234567) == "12,34,567"
    assert fmt("PinCode", 411001) == "411001" and fmt("MobileNo", 9876543210) == "9876543210"
    assert fmt("OptOutNewTaxRegime", "N") == "No" and fmt("StateCode", "N") == "N"
    assert is_empty(0) and is_empty({"a": 0, "b": ""}) and not is_empty(False) and not is_empty("0")


def test_summary_prefers_the_portal_card_and_reads_the_json():
    info = summary(OFFICIAL, ack_no="123456789012345", filing_date="2026-07-10")
    assert info == {"itr_form": "ITR-1", "assessment_year": "2026-27", "ack_no": "123456789012345",
                    "filing_date": "2026-07-10", "name": "ASHA RAO", "pan": "ABCDE1234F"}


def test_official_json_becomes_a_labelled_multi_page_pdf():
    pdf = render_itr_pdf(OFFICIAL, ack_no="123456789012345", filing_date="2026-07-10")
    assert pdf[:5] == b"%PDF-"
    reader, text = _text(pdf)
    assert len(reader.pages) >= 2                                  # 120 tax payments: the table spans pages
    assert "ITR-1 - Assessment Year 2026-27" in text and "123456789012345" in text and "ASHA RAO" in text
    assert "not the portal's copy" in text.lower() and NOTICE.split(".")[0] in text.replace("\n", " ")
    for heading in ("Personal information", "Income and deductions", "Tax computation", "TDS on salary",
                    "Verification", "Creation information"):
        assert heading in text, heading
    assert "12,34,567" in text and "PNEA12345B" in text and "0510002" in text
    assert "Income from HP" not in text and "Rebate 87A" not in text     # zero amounts are left out
    assert text.index("Verification") < text.index("Creation information")   # technical details last
    assert reader.metadata.title == "ITR-1 - Assessment Year 2026-27"


def test_flat_json_from_the_mock_portal():
    data = {"pan": "ABCDE1234F", "name": "Aarav Sharma", "assessment_year": "2025-26", "itr_form": "ITR-1",
            "ack_no": "111122223333444", "filing_date": "2025-07-20",
            "income": {"salary": 900000, "gross_total_income": 875000},
            "employers": [{"tan": "MUMA12345B", "name": "Acme"}], "tax": {"refund": 1200, "tax_payable": 0}}
    reader, text = _text(render_itr_pdf(data))
    assert "ITR-1 - Assessment Year 2025-26" in text and "111122223333444" in text and "Aarav Sharma" in text
    assert "9,00,000" in text and "MUMA12345B" in text and "Tax payable" not in text
