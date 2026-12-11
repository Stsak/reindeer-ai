---
tool: escalate_to_human
args: reason_codes, summary, citations
---
# Review summary

Write the analyst handoff for an escalated file.
- `reason_codes`: from the routing guard only (LOW_CONFIDENCE, HARD_RULE_FAIL, POLICY_CONFLICT, MISSING_DOCS, SLA_EXPIRED)
- `summary`: three sentences at most. State what needs a human decision, not a recommendation on credit.
- `citations`: every claim cites a rule ID or an extracted field with its document and page. Cite nothing that is not in the run context.
