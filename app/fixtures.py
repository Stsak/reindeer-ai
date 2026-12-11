BASE = {
    "application": {"business_name": "Pinecrest Bakery LLC", "ein": "84-1234567", "requested_amount": 350_000,
                    "term_years": 5, "industry_naics": "311811", "years_in_business": 6, "guarantor_fico": 742,
                    "collateral_ltv": 0.55, "has_existing_debt": True},
    "tax_return": {"tax_year": 2025, "annual_revenue": 1_240_000, "net_operating_income": 195_000},
    "pnl_balance_sheet": {"revenue_ttm": 1_236_000, "total_liabilities": 410_000},
    "bank_statement": {"avg_daily_balance": 84_000, "months_covered": 3},
    "pfs": {"guarantor_name": "Dana Whitfield", "ownership_pct": 100},
    "government_id": {"guarantor_name": "Dana Whitfield", "id_expiry": "2029-04-30"},
    "formation_docs": {"entity_type": "LLC", "formation_year": 2019},
    "debt_schedule": {"existing_annual_debt_service": 40_000},
}

FILENAMES = {
    "application": "loan_application_signed.pdf", "tax_return": "business_tax_returns_2024_2025.pdf",
    "pnl_balance_sheet": "ytd_pnl_and_balance_sheet.pdf", "bank_statement": "bank_statements_sep_nov.pdf",
    "pfs": "personal_financial_statement.pdf", "government_id": "drivers_license_scan.jpg",
    "formation_docs": "articles_and_operating_agreement.pdf", "debt_schedule": "business_debt_schedule.pdf",
}

KEYWORDS = [("application", "application"), ("tax", "tax_return"), ("pnl", "pnl_balance_sheet"),
            ("profit", "pnl_balance_sheet"), ("balance_sheet", "pnl_balance_sheet"), ("bank", "bank_statement"),
            ("personal_financial", "pfs"), ("pfs", "pfs"), ("license", "government_id"), ("passport", "government_id"),
            ("_id", "government_id"), ("articles", "formation_docs"), ("operating", "formation_docs"),
            ("formation", "formation_docs"), ("debt", "debt_schedule")]

LABELS = {"application": "signed loan application", "tax_return": "business tax returns (last 2 years)",
          "pnl_balance_sheet": "year-to-date profit & loss and balance sheet",
          "bank_statement": "business bank statements (last 3 months)", "pfs": "personal financial statement",
          "government_id": "government-issued photo ID", "formation_docs": "formation documents",
          "debt_schedule": "business debt schedule"}

ALL = list(BASE)

# overrides: {doc_type: {field: value | [value, confidence]}}
SCENARIOS = {
    "clean": {"label": "Clean file", "omit": [], "overrides": {}},
    "missing_docs": {"label": "Missing documents", "omit": ["bank_statement", "pfs"],
                     "overrides": {"application": {"business_name": "Harbor Lane Florist LLC"}}},
    "low_confidence": {"label": "Low confidence / conflicting revenue", "omit": [],
                       "overrides": {"application": {"business_name": "Ridgeview Auto Repair Inc"},
                                     "tax_return": {"annual_revenue": [1_240_000, 0.71]},
                                     "pnl_balance_sheet": {"revenue_ttm": 1_190_000}}},
    "dscr_conflict": {"label": "Borderline DSCR (P-03 vs P-07)", "omit": [],
                      "overrides": {"application": {"business_name": "Copper Kettle Catering LLC"},
                                    "tax_return": {"net_operating_income": 150_000}}},
    "mixed": {"label": "Missing doc + policy failure", "omit": ["bank_statement"],
              "overrides": {"application": {"business_name": "Northgate Print Shop LLC", "guarantor_fico": 650}}},
}


def package(scenario):
    s = SCENARIOS[scenario]
    return [(FILENAMES[t], s["overrides"].get(t, {})) for t in ALL if t not in s["omit"]]


def classify(filename):
    name = filename.lower().replace(" ", "_").replace("-", "_").replace("&", "")
    for kw, t in KEYWORDS:
        if kw in name:
            return t
    return "other"
