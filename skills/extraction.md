---
tool: extract_fields
args: document_id, doc_type
---
# Extraction

Extract the fields for the document's type. Every field returns `value`, `confidence` (0-1), and `source` (document_id, page).
Never compute ratios. Report what the document says, and lower confidence when it is unclear.
Each step returns `observation`, `conclusion`, `next_tool_call`. Set `next_tool_call` to null when every classified document is extracted.

## Schemas

### application
```json
["business_name", "ein", "requested_amount", "term_years", "industry_naics", "years_in_business", "guarantor_fico", "collateral_ltv", "has_existing_debt"]
```

### tax_return
```json
["tax_year", "annual_revenue", "net_operating_income"]
```

### pnl_balance_sheet
```json
["revenue_ttm", "total_liabilities"]
```

### bank_statement
```json
["avg_daily_balance", "months_covered"]
```

### pfs
```json
["guarantor_name", "ownership_pct"]
```

### government_id
```json
["guarantor_name", "id_expiry"]
```

### formation_docs
```json
["entity_type", "formation_year"]
```

### debt_schedule
```json
["existing_annual_debt_service"]
```
