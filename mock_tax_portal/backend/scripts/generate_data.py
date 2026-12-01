"""Generate made-up test taxpayers for the TaxDesk (mock) portal.

Run:  python scripts/generate_data.py
Writes data/taxpayers.json. Output is deterministic (fixed random seed), so
re-running gives the same file. Every name, PAN, TAN and amount is fictional.
"""

import json
import random
from pathlib import Path

SEED = 20261126
OUT = Path(__file__).resolve().parent.parent / "data" / "taxpayers.json"

# Financial years covered by AIS; filed returns are for the matching AY (FY + 1).
FINANCIAL_YEARS = ["2023-24", "2024-25", "2025-26"]

TAXPAYERS = [
    # pan, name, dob, email, mobile, secure message, otp, notice, years of filed ITRs
    ("ABCDE1234F", "Aarav Sharma", "1990-04-12", "aarav.sharma@example.com", "9800000001",
     "Blue lotus by the lake", False, False, 3),
    ("BCDPM5678L", "Priya Menon", "1988-09-03", "priya.menon@example.com", "9800000002",
     "Monsoon tea at five", False, True, 3),
    ("CDEPK9012M", "Rohan Kapoor", "1993-01-27", "rohan.kapoor@example.com", "9800000003",
     "Red kite over the hills", True, False, 2),
    ("DEFPN3456N", "Ananya Nair", "1995-06-18", "ananya.nair@example.com", "9800000004",
     "Paper boats in July", False, True, 2),
    ("EFGPR7890P", "Vikram Reddy", "1985-11-30", "vikram.reddy@example.com", "9800000005",
     "Old clock on the wall", False, False, 3),
    ("FGHPJ2345Q", "Meera Joshi", "1991-02-14", "meera.joshi@example.com", "9800000006",
     "Jasmine on the balcony", False, False, 3),
]

EMPLOYERS = [
    ("BLRN01234E", "Nimbus Softworks Pvt Ltd"),
    ("MUMQ05678F", "Harbourline Logistics Ltd"),
    ("DELR09123G", "Greenleaf Foods Pvt Ltd"),
    ("HYDS04567H", "Quartz Analytics LLP"),
    ("PNEA08901J", "Riverbend Engineering Ltd"),
]
BANKS = ["Sunrise Bank", "Coastal Co-operative Bank", "Metro Finance Bank", "Unity Savings Bank"]
COMPANIES = ["Orion Power Ltd", "Saffron Textiles Ltd", "Vertex Pharma Ltd", "Lakeside Cement Ltd"]

# AY -> (filing month-day used for the original return)
FILING_DATES = {"2024-25": "2024-07-{d:02d}", "2025-26": "2025-07-{d:02d}", "2026-27": "2026-07-{d:02d}"}
STATUSES = ["ITR Processed", "ITR Processed - Refund Issued", "Successfully e-Verified"]


def ay_for(fy: str) -> str:
    start = int(fy[:4]) + 1
    return f"{start}-{str(start + 1)[2:]}"


def slab_tax(income: int) -> int:
    """Rough new-regime style tax, good enough for mock data."""
    slabs = [(300000, 0.0), (700000, 0.05), (1000000, 0.10), (1200000, 0.15), (1500000, 0.20)]
    tax, prev = 0.0, 0
    for limit, rate in slabs:
        if income > prev:
            tax += (min(income, limit) - prev) * rate
        prev = limit
    if income > 1500000:
        tax += (income - 1500000) * 0.30
    if income <= 700000:
        tax = 0
    return int(round(tax * 1.04))  # with 4% cess


def make_ais(rng, pan, name, fy, employer, salary):
    interest = []
    for bank in rng.sample(BANKS, rng.randint(1, 2)):
        amount = rng.randint(4000, 60000)
        interest.append({
            "bank": bank,
            "account_type": rng.choice(["Savings", "Fixed Deposit"]),
            "amount": amount,
            "tds": int(amount * 0.10) if amount > 40000 else 0,
        })
    dividends = []
    for company in rng.sample(COMPANIES, rng.randint(0, 2)):
        amount = rng.randint(1500, 25000)
        dividends.append({"company": company, "amount": amount, "tds": int(amount * 0.10) if amount > 5000 else 0})

    tds_salary = slab_tax(salary - 75000)
    salary_rows = [{
        "employer_tan": employer[0],
        "employer_name": employer[1],
        "gross_salary": salary,
        "tds": tds_salary,
    }]
    totals = {
        "salary": salary,
        "interest": sum(r["amount"] for r in interest),
        "dividends": sum(r["amount"] for r in dividends),
        "tds": tds_salary + sum(r["tds"] for r in interest) + sum(r["tds"] for r in dividends),
    }
    return {
        "pan": pan,
        "name": name,
        "financial_year": fy,
        "assessment_year": ay_for(fy),
        "generated_on": f"{int(fy[:4]) + 1}-06-15",
        "salary": salary_rows,
        "interest": interest,
        "dividends": dividends,
        "totals": totals,
    }


def make_return(rng, pan, ais, status):
    ay = ais["assessment_year"]
    t = ais["totals"]
    gross_total = t["salary"] - 75000 + t["interest"] + t["dividends"]
    has_other = t["dividends"] > 0 or t["interest"] > 50000
    tax = slab_tax(gross_total)
    refund = max(0, t["tds"] - tax)
    return {
        "pan": pan,
        "assessment_year": ay,
        "itr_form": "ITR-2" if has_other else "ITR-1",
        "filing_type": "Original",
        "filing_date": FILING_DATES[ay].format(d=rng.randint(5, 30)),
        "ack_no": str(rng.randint(10**14, 10**15 - 1)),
        "status": status,
        "gross_total_income": gross_total,
        "total_tax_liability": tax,
        "taxes_paid": t["tds"],
        "refund": refund,
        "tax_payable": max(0, tax - t["tds"]),
    }


def main():
    rng = random.Random(SEED)
    out = []
    for pan, name, dob, email, mobile, msg, otp, notice, years_filed in TAXPAYERS:
        employer = rng.choice(EMPLOYERS)
        salary = rng.randrange(700000, 2400000, 5000)
        ais_by_fy, returns = {}, []
        for i, fy in enumerate(FINANCIAL_YEARS):
            salary = int(salary * (1 + rng.uniform(0.04, 0.12))) // 1000 * 1000 if i else salary
            ais_by_fy[fy] = make_ais(rng, pan, name, fy, employer, salary)
        for fy in FINANCIAL_YEARS[-years_filed:]:
            status = "Successfully e-Verified" if fy == FINANCIAL_YEARS[-1] else rng.choice(STATUSES[:2])
            returns.append(make_return(rng, pan, ais_by_fy[fy], status))
        returns.sort(key=lambda r: r["assessment_year"], reverse=True)
        out.append({
            "pan": pan,
            "name": name,
            "dob": dob,
            "email": email,
            "mobile": mobile,
            "password": "Test@1234",
            "secure_message": msg,
            "otp_enabled": otp,
            "show_notice": notice,
            "ais": ais_by_fy,
            "filed_returns": returns,
        })

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"_note": "Fictional test data for TaxDesk (mock). Not real taxpayers.",
                               "taxpayers": out}, indent=2) + "\n")
    print(f"Wrote {len(out)} taxpayers to {OUT}")


if __name__ == "__main__":
    main()
