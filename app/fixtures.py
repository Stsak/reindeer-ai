import json
import subprocess
import tempfile
from pathlib import Path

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


_MONEY = {"requested_amount", "annual_revenue", "net_operating_income", "revenue_ttm",
          "total_liabilities", "avg_daily_balance", "existing_annual_debt_service"}
_ID_CACHE = {}


def _fmt_val(k, v):
    if k in _MONEY:
        return f"${v:,.0f}"
    if k == "collateral_ltv":
        return f"{v} ({round(v * 100)}%)"
    if k == "ownership_pct":
        return f"{v}%"
    if k == "has_existing_debt":
        return "Yes (true)" if v else "No (false)"
    return str(v)


def _pdf_doc(mediabox, draw):
    cmds = []
    def esc(s):
        return str(s).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    class C:
        def rect(self, x, y, w, h, rgb, fill=True, stroke=None, lw=0.6):
            r, g, b = rgb
            cmds.append(f"{r:.2f} {g:.2f} {b:.2f} rg {x:.1f} {y:.1f} {w:.1f} {h:.1f} re {'B' if fill and stroke else 'f' if fill else 'S'}")
            if stroke and not fill:
                sr, sg, sb = stroke
                cmds[-1] = f"{lw:.2f} w {sr:.2f} {sg:.2f} {sb:.2f} RG {x:.1f} {y:.1f} {w:.1f} {h:.1f} re S"
            elif stroke:
                sr, sg, sb = stroke
                cmds[-1] = f"{lw:.2f} w {r:.2f} {g:.2f} {b:.2f} rg {sr:.2f} {sg:.2f} {sb:.2f} RG {x:.1f} {y:.1f} {w:.1f} {h:.1f} re B"
        def line(self, x1, y1, x2, y2, rgb=(0.82, 0.85, 0.89), lw=0.6):
            r, g, b = rgb
            cmds.append(f"{lw:.2f} w {r:.2f} {g:.2f} {b:.2f} RG {x1:.1f} {y1:.1f} m {x2:.1f} {y2:.1f} l S")
        def text(self, x, y, s, size=10, font="F1", rgb=(0.10, 0.14, 0.20)):
            r, g, b = rgb
            cmds.append(f"{r:.2f} {g:.2f} {b:.2f} rg BT /{font} {size} Tf 1 0 0 1 {x:.1f} {y:.1f} Tm ({esc(s)}) Tj ET")
    draw(C())
    stream = "\n".join(cmds).encode("latin-1", "replace")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (f"<< /Type /Page /Parent 2 0 R /MediaBox [{mediabox}] /Contents 4 0 R "
         "/Resources << /Font << /F1 5 0 R /F2 6 0 R /F3 7 0 R >> >> >>").encode(),
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
    ]
    out, offs = bytearray(b"%PDF-1.4\n"), []
    for i, body in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xp = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offs:
        out += f"{off:010d} 00000 n \n".encode()
    return bytes(out + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xp}\n%%EOF\n".encode())


_DOC_STYLE = {
    "application": ((0.11, 0.24, 0.48), "REINDEER REGIONAL BANK · COMMERCIAL LENDING", "SMALL BUSINESS TERM LOAN APPLICATION", "Ref: APP-2026-0417"),
    "tax_return": ((0.15, 0.19, 0.25), "DEPARTMENT OF THE TREASURY · INTERNAL REVENUE SERVICE", "FORM 1120-S · U.S. BUSINESS TAX RETURN", "OMB No. 1545-0123"),
    "pnl_balance_sheet": ((0.09, 0.30, 0.36), "CPA PREPARED FINANCIAL PACKAGE (UNAUDITED)", "YTD PROFIT & LOSS AND BALANCE SHEET", "Basis: TTM Accrual"),
    "bank_statement": ((0.10, 0.33, 0.56), "PACIFIC HORIZON COMMERCIAL BANK", "BUSINESS CHECKING ACCOUNT STATEMENT", "Acct: XXXX-4821"),
    "pfs": ((0.13, 0.22, 0.38), "U.S. SMALL BUSINESS ADMINISTRATION · FORM 413", "PERSONAL FINANCIAL STATEMENT (PFS)", "Guarantor Schedule"),
    "formation_docs": ((0.20, 0.22, 0.27), "OFFICE OF THE SECRETARY OF STATE · CORPORATE FILINGS", "CERTIFICATE OF FORMATION & OPERATING AGREEMENT", "Filing: SOS-2019-88412"),
    "debt_schedule": ((0.18, 0.23, 0.44), "COMMERCIAL CREDIT SCHEDULE", "SCHEDULE OF EXISTING BUSINESS DEBT", "Certified Schedule"),
}


def make_pdf(doc_type, biz, overrides=None):
    ov = overrides or {}
    g = lambda k: (ov[k][0], ov[k][1]) if isinstance(ov.get(k), list) else (ov.get(k, BASE[doc_type][k]), 1.0)
    rgb, org, title, ref = _DOC_STYLE[doc_type]

    def val_row(k, label=None):
        v, conf = g(k)
        return (label or k.replace("_", " ").title(), _fmt_val(k, v), conf)

    if doc_type == "application":
        sections = [
            ("BORROWER PROFILE", [val_row("business_name", "Business Legal Name"), val_row("ein", "Federal Tax ID (EIN)"),
                                  val_row("industry_naics", "Industry NAICS Code"), ("Time in Business", f"{g('years_in_business')[0]} years", 1.0)]),
            ("FACILITY REQUEST & CREDIT PROFILE", [val_row("requested_amount", "Requested Loan Amount"), ("Requested Term", f"{g('term_years')[0]} years", 1.0),
                                                   val_row("guarantor_fico", "Guarantor FICO Score"), val_row("collateral_ltv", "Proposed Collateral LTV"),
                                                   val_row("has_existing_debt", "Existing Debt Declared")]),
        ]
        note_box = ("APPLICANT ATTESTATION & SIGNATURE", "/s/ Dana Whitfield, Managing Member · Executed & Verified 2026-03-02")
    elif doc_type == "tax_return":
        sections = [
            ("TAXPAYER IDENTIFICATION", [("Business Legal Name", biz, 1.0), val_row("tax_year", "Tax Return Year"), ("Accounting Method", "Accrual", 1.0)]),
            ("INCOME & OPERATING CASH FLOW", [val_row("annual_revenue", "Line 1c · Annual Revenue (Gross)"), val_row("net_operating_income", "Line 21 · Net Operating Income")]),
        ]
        note_box = ("PAID PREPARER DECLARATION", "Prepared by Mercer & Sato LLP, CPA · IRS E-File Transcript Verified")
    elif doc_type == "pnl_balance_sheet":
        sections = [
            ("STATEMENT OF OPERATIONS (TRAILING 12 MONTHS)", [("Applicant Business", biz, 1.0), val_row("revenue_ttm", "Revenue (TTM)"), ("General Ledger Status", "Reconciled", 1.0)]),
            ("BALANCE SHEET SUMMARY", [val_row("total_liabilities", "Total Liabilities"), ("Working Capital", "Positive net equity reported", 1.0)]),
        ]
        note_box = ("ACCOUNTING ATTESTATION", "Management-prepared statement compiled from company ledger for lender intake.")
    elif doc_type == "bank_statement":
        sections = [
            ("ACCOUNT & STATEMENT SUMMARY", [("Account Holder", biz, 1.0), ("Months Covered", f"{g('months_covered')[0]} months (Sep - Nov)", 1.0),
                                             val_row("avg_daily_balance", "Average Daily Balance")]),
            ("MONTHLY CYCLE STATUS", [("September Cycle", "Closed in good standing (0 NSF)", 1.0), ("October Cycle", "Closed in good standing (0 NSF)", 1.0),
                                      ("November Cycle", "Closed in good standing (0 NSF)", 1.0)]),
        ]
        note_box = ("INSTITUTIONAL NOTICE", "Official statement extract generated by Pacific Horizon Commercial Bank.")
    elif doc_type == "pfs":
        gname = g("guarantor_name")[0]
        sections = [("GUARANTOR & OWNERSHIP DISCLOSURE", [("Guarantor Full Legal Name", gname, 1.0), ("Applicant Entity", biz, 1.0),
                                                           val_row("ownership_pct", "Business Ownership Percentage"), ("Credit Release", "Signed authorization on file", 1.0)])]
        note_box = ("GUARANTOR CERTIFICATION", f"/s/ {gname} · Certified true and complete personal financial disclosure.")
    elif doc_type == "formation_docs":
        sections = [("ENTITY STANDING RECORD", [("Registered Entity Name", biz, 1.0), val_row("entity_type", "Entity Type"),
                                               val_row("formation_year", "Formation Year"), ("Standing Status", "Active / Good Standing", 1.0)])]
        note_box = ("SECRETARY OF STATE CERTIFICATION", "Certified filing of organizational articles and executed operating agreement.")
    else:
        sections = [("EXISTING BUSINESS DEBT SCHEDULE", [("Obligor Business Name", biz, 1.0), ("Facility", "First Commerce Equipment Finance · Term Note", 1.0),
                                                         val_row("existing_annual_debt_service", "Total Existing Annual Debt Service")])]
        note_box = ("BORROWER CERTIFICATION", "Borrower certifies schedule reflects all active commercial obligations.")

    def draw(c):
        c.rect(42, 706, 528, 56, rgb)
        c.rect(42, 703, 528, 3, (0.78, 0.64, 0.24))
        c.text(56, 742, org, size=8, font="F2", rgb=(0.82, 0.88, 0.98))
        c.text(56, 722, title, size=12, font="F2", rgb=(1, 1, 1))
        c.text(448, 725, ref, size=8, font="F3", rgb=(0.90, 0.94, 1.0))

        c.rect(42, 666, 528, 28, (0.97, 0.98, 0.99), stroke=(0.86, 0.89, 0.93))
        c.text(54, 677, f"APPLICANT: {biz}", size=9, font="F2")
        c.text(412, 677, "INTAKE PACKAGE · PAGE 1 OF 1", size=8, font="F1", rgb=(0.40, 0.46, 0.54))

        y = 638
        for sec_title, rows in sections:
            c.text(46, y, sec_title, size=8.5, font="F2", rgb=rgb)
            c.line(42, y - 6, 570, y - 6, rgb=rgb, lw=1.0)
            y -= 28
            for idx, (lbl, val, conf) in enumerate(rows):
                rh = 34 if conf < 0.95 else 22
                bg = (0.97, 0.98, 0.99) if idx % 2 == 0 else (1.0, 1.0, 1.0)
                c.rect(42, y - (14 if conf < 0.95 else 4), 528, rh, bg, stroke=(0.91, 0.93, 0.96), lw=0.4)
                c.text(54, y + 3, lbl, size=9.5, font="F1", rgb=(0.24, 0.30, 0.38))
                if conf < 0.95:
                    c.rect(322, y - 1, 168, 15, (0.87, 0.88, 0.90))
                    c.text(328, y + 3, val, size=9.5, font="F3", rgb=(0.18, 0.20, 0.24))
                    c.text(54, y - 9, "[SCAN ARTIFACT: smudged ink on thousands digit - low OCR legibility; verify manually]",
                           size=7.5, font="F2", rgb=(0.68, 0.16, 0.16))
                else:
                    c.text(328, y + 3, val, size=9.5, font="F3", rgb=(0.06, 0.09, 0.14))
                y -= rh + 2
            y -= 16

        y = min(y, 185)
        c.rect(42, y - 34, 528, 42, (0.96, 0.97, 0.99), stroke=(0.82, 0.85, 0.90))
        c.text(54, y - 8, note_box[0], size=8, font="F2", rgb=rgb)
        c.text(54, y - 24, note_box[1], size=9, font="F1", rgb=(0.22, 0.27, 0.35))

        c.line(42, 48, 570, 48)
        c.text(46, 35, "Reindeer Regional Bank · Commercial Loan Intake Document · Confidential", size=7.5, rgb=(0.45, 0.51, 0.58))
        c.text(520, 35, "Page 1 of 1", size=7.5, rgb=(0.45, 0.51, 0.58))

    return _pdf_doc("0 0 612 792", draw)


def make_id_jpg(guarantor_name="Dana Whitfield", id_expiry="2029-04-30"):
    key = (guarantor_name, id_expiry)
    if key in _ID_CACHE:
        return _ID_CACHE[key]
    def draw(c):
        c.rect(0, 0, 420, 260, (0.95, 0.97, 1.0))
        c.rect(8, 8, 404, 244, (0.98, 0.99, 1.0), stroke=(0.76, 0.82, 0.90), lw=1.0)
        c.rect(8, 208, 404, 44, (0.11, 0.26, 0.52))
        c.rect(8, 205, 404, 3, (0.84, 0.68, 0.22))
        c.text(22, 232, "STATE OF CALIFORNIA · DEPARTMENT OF MOTOR VEHICLES", size=8, font="F2", rgb=(0.84, 0.90, 0.99))
        c.text(22, 215, "DRIVER LICENSE", size=14, font="F2", rgb=(1, 1, 1))
        c.rect(342, 215, 56, 20, (0.84, 0.68, 0.22))
        c.text(350, 221, "REAL ID", size=9, font="F2", rgb=(0.10, 0.16, 0.28))

        c.rect(22, 68, 102, 124, (0.86, 0.90, 0.95), stroke=(0.68, 0.74, 0.82), lw=0.8)
        c.rect(55, 134, 36, 38, (0.34, 0.42, 0.54))
        c.rect(38, 76, 70, 50, (0.28, 0.36, 0.48))

        c.text(142, 178, "DL NO:", size=9, font="F2", rgb=(0.55, 0.14, 0.14))
        c.text(204, 178, "DL-8841-9920", size=11, font="F3", rgb=(0.55, 0.14, 0.14))
        c.text(142, 154, "EXPIRES:", size=9, font="F2", rgb=(0.55, 0.14, 0.14))
        c.text(204, 154, id_expiry, size=11, font="F3", rgb=(0.55, 0.14, 0.14))
        c.line(142, 144, 396, 144, rgb=(0.82, 0.86, 0.92))
        c.text(142, 126, "NAME:", size=9, font="F2", rgb=(0.35, 0.40, 0.48))
        c.text(190, 126, guarantor_name.upper(), size=12, font="F2", rgb=(0.06, 0.10, 0.18))
        c.text(142, 104, "DOB: 1984-07-19   CLASS: C   END: NONE", size=9, font="F3", rgb=(0.18, 0.23, 0.30))
        c.text(142, 84, "ISS: 2024-04-30   STATUS: VALID PHOTO ID", size=9, font="F2", rgb=(0.08, 0.42, 0.24))

        c.text(22, 48, f"/s/ {guarantor_name}", size=9, font="F1", rgb=(0.22, 0.28, 0.38))
        c.line(22, 43, 124, 43, rgb=(0.55, 0.60, 0.68))
        for x in range(142, 392, 6):
            c.rect(x, 22, 2 + (x % 3), 18, (0.14, 0.18, 0.25))

    with tempfile.TemporaryDirectory() as td:
        p, j = Path(td) / "id.pdf", Path(td) / "id.jpg"
        p.write_bytes(_pdf_doc("0 0 420 260", draw))
        subprocess.run(["/usr/bin/sips", "-s", "format", "jpeg", "-Z", "720", "-s", "formatOptions", "80",
                        str(p), "--out", str(j)], check=True, stdout=subprocess.DEVNULL)
        _ID_CACHE[key] = j.read_bytes()
    return _ID_CACHE[key]


def make_doc_bytes(doc_type, biz, overrides=None):
    if doc_type == "government_id":
        g = {**BASE["government_id"], **(overrides or {})}
        return make_id_jpg(g["guarantor_name"], g["id_expiry"])
    return make_pdf(doc_type, biz, overrides)


def package_bytes(scenario):
    s = SCENARIOS[scenario]
    biz = s["overrides"].get("application", {}).get("business_name", BASE["application"]["business_name"])
    return [(FILENAMES[t], make_doc_bytes(t, biz, s["overrides"].get(t, {})), s["overrides"].get(t, {}))
            for t in ALL if t not in s["omit"]]
