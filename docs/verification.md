# Semantic Verification — Loan Intake Agent

Purpose: verify the agent's behavior semantically (does it do the right thing for the right reason), not just syntactically.

## Scope

_TBD_

## Method

_TBD_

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

_TBD_ (run against the live or mock harness and record outcomes here)
