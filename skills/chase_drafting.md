---
tool: request_missing_docs
args: missing_items, explanation
---
# Chase drafting

## Objective
Draft one outbound request for missing documents by calling `request_missing_docs` once, then stop. The approved template supplies the greeting, bulleted checklist, Day 10 deadline, and sign-off.

## Required Arguments
- `missing_items`: Copy the exact canonical key strings from `missing` in the run context (e.g., `bank_statement`, `pfs`, `debt_schedule`), never display names or abbreviations.
- `explanation`: 1-2 plain-language sentences explaining why the listed documents are required to complete intake review.

## Stage & Tone Guidance
- `chase_attempt == 0` (initial request): Clear, helpful tone listing every item in `missing` (on partial responses, request only what remains).
- `chase_attempt == 1` (Day 3 reminder): Courteous follow-up noting the file is waiting on the remaining items.
- `chase_attempt >= 2` (Day 7 final notice): Direct, time-sensitive tone stating prompt upload is needed before escalation to manual review.

## Hard Compliance Guardrails
- Never mention approval, decline, denial, pre-qualification, guarantees, credit decisions, interest rates, or likelihood of funding.
- Never ask for any document, personal detail, or action outside `missing`.
- Call `request_missing_docs` at most once per run.

## Example
`{"observation": "P-06 lists missing: bank_statement, pfs; chase_attempt is 0.", "conclusion": "Send Day 0 request for exact canonical keys without outcome language."}` -> `request_missing_docs({"missing_items": ["bank_statement", "pfs"], "explanation": "Recent business bank statements verify cash activity, and a personal financial statement is required for each guarantor with 20% or more ownership."})`
