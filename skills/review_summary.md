---
tool: escalate_to_human
args: reason_codes, summary, citations
---
# Review summary

## Objective
Create one analyst handoff task for an escalated loan file by calling `escalate_to_human` once, then stop.

## Required Arguments
- `reason_codes`: Copy exact codes from `extra.reasons` (subset of `LOW_CONFIDENCE`, `HARD_RULE_FAIL`, `POLICY_CONFLICT`, `MISSING_DOCS`, `SLA_EXPIRED`).
- `summary`: Three sentences at most. State clearly which discrepancy, policy issue, or expired chase SLA requires an analyst decision.
- `citations`: Array of evidence objects using ONLY these shapes:
  - Rule evidence: `{"rule": "P-03", "detail": "..."}` (any rule `P-01` to `P-07` in `policy`).
  - Field evidence: `{"field": "annual_revenue", "detail": "...", "source": {"document_id": "D-0002", "page": 1}}` (ONLY keys present inside `fields`; for missing docs or SLA expiry, always cite rule `"P-06"`, never `"field": "missing"`).

## Hard Compliance Guardrails
- Never recommend credit approval, decline, or loan pricing — summarize only what needs human verification or sign-off.
- Never fabricate field values, rule statuses, document IDs, or page numbers not present in the run context.
- Call `escalate_to_human` at most once per run.

## Example
`{"observation": "Escalated with POLICY_CONFLICT; P-03 fail (DSCR 1.18) and P-07 conflict (LTV 0.55).", "conclusion": "Escalate with rule and source field citations for credit-officer sign-off review."}` -> `escalate_to_human({"reason_codes": ["POLICY_CONFLICT"], "summary": "DSCR is 1.18, below the 1.25 minimum in P-03 but eligible for exception under P-07 with collateral LTV at 0.55. An analyst must confirm the compensating factor and record credit-officer sign-off.", "citations": [{"rule": "P-03", "detail": "DSCR 1.18 < 1.25"}, {"rule": "P-07", "detail": "DSCR 1.18 with LTV 0.55 pending sign-off"}, {"field": "net_operating_income", "detail": "NOI 150000", "source": {"document_id": "D-0002", "page": 1}}]})`
