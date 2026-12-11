REQUIRED_DOCS = ["application", "tax_return", "pnl_balance_sheet", "bank_statement",
                 "pfs", "government_id", "formation_docs"]
CRITICAL = {"requested_amount", "annual_revenue", "net_operating_income",
            "existing_annual_debt_service", "ownership_pct", "ein"}
THRESHOLD = {True: 0.95, False: 0.85}
PROHIBITED_NAICS = {"713210", "522390"}
RATE, MIN_DSCR, FLOOR_DSCR, MAX_LTV = 0.09, 1.25, 1.15, 0.60


def val(fields, name):
    f = fields.get(name)
    return f["value"] if f else None


def annual_payment(amount, years):
    r, n = RATE / 12, years * 12
    return round(amount * r / (1 - (1 + r) ** -n) * 12)


def missing_docs(fields, doc_types):
    need = REQUIRED_DOCS + (["debt_schedule"] if val(fields, "has_existing_debt") else [])
    return [d for d in need if d not in doc_types]


def flags(fields):
    out = [{"field": k, "reason": "low_confidence", "confidence": f["confidence"], "source": f["source"]}
           for k, f in fields.items() if f["confidence"] < THRESHOLD[k in CRITICAL]]
    out += [{"field": k, "reason": "cross_document_conflict", "conflicts_with": f["conflicts_with"],
             "source": f["source"]} for k, f in fields.items() if f.get("conflicts_with")]
    return out


def check_policy(fields, doc_types):
    v = lambda n: val(fields, n)
    res = []

    def rule(rid, desc, ok, inputs, status=None):
        st = status or ("pending" if ok is None else "pass" if ok else "fail")
        res.append({"rule": rid, "desc": desc, "status": st, "inputs": inputs})

    amt, years = v("requested_amount"), v("term_years")
    rule("P-01", "Loan amount $50K-$2M", None if amt is None else 50_000 <= amt <= 2_000_000, {"requested_amount": amt})
    tib = v("years_in_business")
    rule("P-02", "Time in business >= 2 years", None if tib is None else tib >= 2, {"years_in_business": tib})

    noi, debt = v("net_operating_income"), v("existing_annual_debt_service")
    if debt is None and not v("has_existing_debt"):
        debt = 0
    dscr = None
    if None not in (noi, debt, amt, years):
        dscr = round(noi / (debt + annual_payment(amt, years)), 2)
    dscr_in = {"net_operating_income": noi, "existing_debt_service": debt,
               "proposed_payment": annual_payment(amt, years) if amt and years else None, "dscr": dscr}
    rule("P-03", f"DSCR >= {MIN_DSCR}", None if dscr is None else dscr >= MIN_DSCR, dscr_in)

    fico = v("guarantor_fico")
    rule("P-04", "Guarantor credit score >= 680", None if fico is None else fico >= 680, {"guarantor_fico": fico})
    naics = v("industry_naics")
    rule("P-05", "Industry not prohibited", None if naics is None else naics not in PROHIBITED_NAICS, {"industry_naics": naics})
    miss = missing_docs(fields, doc_types)
    rule("P-06", "All required documents present", not miss, {"missing": miss})

    ltv = v("collateral_ltv")
    if dscr is None or dscr >= MIN_DSCR:
        rule("P-07", "DSCR exception path", None, {"dscr": dscr}, status="n/a" if dscr else "pending")
    elif dscr >= FLOOR_DSCR and ltv is not None and ltv <= MAX_LTV:
        rule("P-07", "DSCR 1.15-1.25 allowed with compensating factor + credit-officer sign-off", None,
             {"dscr": dscr, "collateral_ltv": ltv, "credit_officer_signoff": False}, status="conflict")
    else:
        rule("P-07", "DSCR exception path", False, {"dscr": dscr, "collateral_ltv": ltv})
    return res


def required_route(policy, field_flags):
    by = {r["rule"]: r for r in policy}
    reasons = []
    if field_flags:
        reasons.append("LOW_CONFIDENCE")
    if any(by[r]["status"] == "fail" for r in ("P-01", "P-02", "P-04", "P-05")) or (
            by["P-03"]["status"] == "fail" and by["P-07"]["status"] == "fail"):
        reasons.append("HARD_RULE_FAIL")
    if by["P-07"]["status"] == "conflict":
        reasons.append("POLICY_CONFLICT")
    if reasons:
        return "human_review", reasons + (["MISSING_DOCS"] if by["P-06"]["status"] == "fail" else [])
    if by["P-06"]["status"] == "fail":
        return "customer_chase", ["MISSING_DOCS"]
    return "underwriting_ready", []
