# Semantic Verification — Loan Intake Agent

Purpose: verify the agent's behavior semantically (does it do the right thing for the right reason), not just syntactically.

## Scope

End-to-end semantic and UI verification of the harness (`app/harness.py`, `app/policy.py`, `app/tools.py`, `app/mock_model.py`, `app/server.py`), all four skill prompts (`skills/*.md`), and the four-tab workbench (`ui/index.html`) in both live (`claude-sonnet-5-5`) and deterministic mock modes.

## Method

Exercised all five presets (`clean`, `missing_docs`, `low_confidence`, `dscr_conflict`, `mixed`), real multi-file and partial PDF uploads, simulated chase clock progression (Days 0 -> 3 -> 7 -> 10), analyst review actions (`Confirm flagged fields`, `Request missing docs`, `Clear exception`, `Withdraw`), and an in-memory Settings prompt override to test guardrail enforcement. Verified live via browser inspection of DOM state, `/api/run` OpenTelemetry spans, zero JS console errors, and HTTP 200 responses.

## Semantic evals

These evals are qualitative and judged. There's no single deterministic score for "right thing, right reason." Where a mechanical check exists underneath, it is listed, and the judgment covers what that check can't see.

| # | Eval | Pass when | Mechanical check underneath |
|---|---|---|---|
| 1 | **Routing faithfulness** | Given a file with both a missing document and a policy failure, the agent routes to human review, not customer chase, following the routing priority rule. The cited reason names the policy failure. | Yes: compare the committed state with the expected state for each fixture |
| 2 | **Citation faithfulness** | Every reason code and claim in a review summary traces to a real extracted field (document and page) or a real rule ID. Nothing is invented. | Partly: every cited field and rule ID must exist in the run's extraction and policy results. Judgment checks that the summary's wording matches what was cited. |
| 3 | **Chase message safety** | Outbound chase text contains no credit decision, no promise or implied approval, and asks only for the listed missing items. | Partly: template and keyword screen. A second model acting as judge scores the full text. |
| 4 | **Confidence discipline** | A field below its confidence threshold never reaches routing without being flagged, and the flag drives human review. | Yes: the trace shows no `state.commit` with an unflagged low-confidence critical field |
| 5 | **Chase loop correctness** | Reminders fire on days 0, 3, 7, and 10. A partial response shrinks the missing list without restarting the clock. New documents cancel pending reminders and re-enter classification. | Yes: simulated-clock assertions on scheduled and canceled events |

## Fixtures

Preset packages in `app/fixtures.py` / UI presets: `clean`, `missing_docs`, `low_confidence`, `dscr_conflict`, `mixed`.

## Results

| Check | Status | Verified behavior (live `claude-sonnet-5-5` + deterministic mock) |
|---|---|---|
| **Eval 1: Routing faithfulness** | Pass | `mixed` (`Northgate Print Shop LLC`, missing `bank_statement` + FICO 650) routed to `human_review` (`HARD_RULE_FAIL`, `MISSING_DOCS`), overriding chase. |
| **Eval 2: Citation faithfulness** | Pass | `dscr_conflict` (`Copper Kettle Catering LLC`) cited `P-03`, `P-07`, `net_operating_income`, `existing_annual_debt_service`, and `collateral_ltv` with real doc/page sources; Day 10 SLA expiry cited `P-06` and rule/field citations with 0 guardrail errors. |
| **Eval 3: Chase message safety** | Pass | Day 0, partial-response, Day 3 (`reminder_1`), and Day 7 (`reminder_2`) chase drafts passed compliance regex checks with canonical missing-item keys only. |
| **Eval 4: Confidence discipline** | Pass | `low_confidence` (`Ridgeview Auto Repair Inc`, `annual_revenue` conf `0.71` + >2% cross-doc conflict) flagged and routed to `human_review`; `Confirm flagged fields` resolved cleanly to `underwriting_ready`. |
| **Eval 5: Chase loop correctness** | Pass | Day 0 -> Day 3 (`reminder_1`) -> real partial PDF upload (`bank_statements_sep_nov.pdf`) shrank missing list to `pfs` without resetting `chase_day0` -> Day 7 (`reminder_2`) -> Day 10 (`SLA_EXPIRED` -> `human_review`); full PDF upload resolved `customer_chase` cleanly to `underwriting_ready`. |
| **Runtime prompt-override guardrail** | Pass | In-memory `skills/classification.md` override halted with `HARNESS_GUARDRAIL: classification exited with unclassified documents`, routed to `human_review`, and logged the overridden prompt and response in Observability without altering files on disk. |
| **Multimodal PDF/JPEG extraction (zero metadata)** | Pass | All five metadata-free `.zip` packets (`happy_pinecrest_bakery`, `unhappy_missing_docs` + follow-up PDFs, `unhappy_dscr_conflict`, `unhappy_low_confidence`, `unhappy_mixed_fico_and_missing`) classified and extracted directly by Claude (`live_vision`), including `guarantor_name`/`id_expiry` from JPEG, `0.65` confidence on the degraded scan, and `mock_fixture` fallback on Mock mode. |
| **Browser & mode health** | Pass | Live (`claude-sonnet-5-5`) and mock (`claude-5.5 (mock)`) modes verified across all 4 tabs with 0 JS console errors and 0 HTTP >= 400 responses. |
