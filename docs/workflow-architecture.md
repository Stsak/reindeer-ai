# Workflow & Architecture — Loan Intake Agent (First Pass)

> Draft for review. Fake data only. The agent is not built yet; this describes the design.

## 1. Scope and assumptions

- **Customer:** hypothetical regional bank, about $10B in assets, about 12,000 loan applications a year.
- **Product in the demo data:** small-business term loan, $50K–$2M, 3–7 year term.
- **Workflow:** loan intake, with the missing-document chase as the main exception path.
- **Agent goal:** turn an incoming application package into a complete, verified, underwriting-ready file, or route it to a customer chase or to human review, with a cited reason for every decision.
- **Hard boundary:** the agent never approves or declines credit. It prepares, checks, chases, and routes.

### Fake document checklist (small-business term loan)

| Document | Required when |
|---|---|
| Signed loan application | Always |
| Business tax returns, last 2 years | Always |
| YTD profit & loss + balance sheet | Always |
| Business bank statements, last 3 months | Always |
| Personal financial statement | Each guarantor with ≥20% ownership |
| Government ID | Each guarantor |
| Formation documents (articles, operating agreement) | Always |
| Debt schedule | If existing business debt is declared |

### Fake policy rules (deterministic)

| Rule ID | Rule | Outcome if failed |
|---|---|---|
| P-01 | Loan amount between $50K and $2M | Human review |
| P-02 | Time in business ≥ 2 years | Human review |
| P-03 | Debt service coverage ratio (DSCR) ≥ 1.25 | Human review (see P-07) |
| P-04 | Each guarantor's credit score ≥ 680 | Human review |
| P-05 | Industry not on the prohibited list | Human review |
| P-06 | All required documents present and within date limits | Customer chase |
| P-07 | DSCR between 1.15 and 1.25 is allowed **with** a documented compensating factor (for example, collateral loan-to-value ≤ 60%) and credit-officer sign-off | Human review with both rules cited |

P-03 and P-07 are deliberately in tension. That gives us the "conflicting policy rule" exception.

## 2. Workflow overview

The workflow is **non-linear**. Routing is a state on the loan file, not a final step. A file can move from chase back to extraction, or from human review back to underwriting-ready, as new information arrives.

```mermaid
stateDiagram-v2
    [*] --> Received: Email or portal arrival
    Received --> Classifying
    Classifying --> Extracting
    Extracting --> PolicyCheck
    PolicyCheck --> UnderwritingReady: All rules pass, confidence OK
    PolicyCheck --> CustomerChase: Missing, expired, or unreadable documents
    PolicyCheck --> HumanReview: Low confidence, policy failure, or rule conflict
    CustomerChase --> Classifying: Customer sends new documents
    CustomerChase --> HumanReview: Chase SLA expires
    HumanReview --> Extracting: Analyst corrects fields
    HumanReview --> CustomerChase: Analyst requests more documents
    HumanReview --> UnderwritingReady: Analyst clears exception
    HumanReview --> Withdrawn: Analyst closes file
    UnderwritingReady --> Classifying: Late document arrives
    UnderwritingReady --> [*]: Handed to underwriting
    Withdrawn --> [*]
```

### Stage by stage

| Stage | What happens | Who does it | Output |
|---|---|---|---|
| **Trigger** | A new email in the intake mailbox or a portal upload creates or updates a loan file. Attachments are matched to an existing file by application ID or sender, or a new file is opened. | Deterministic (ingest service) | `loan_file_id`, `run_id`, raw documents |
| **Classification** | Each document is labeled (tax return, bank statement, ID, etc.) with a confidence score. Duplicates and irrelevant attachments are flagged. | LLM via `classify_document` | Document type + confidence for each document |
| **Extraction** | Fields are extracted into a fixed schema. Each field gets a value, a confidence score, and a source reference (document, page, snippet). Values that appear in several documents are cross-checked. | LLM via `extract_fields`, plus deterministic cross-checks | `ExtractedApplication` with a confidence for each field |
| **Policy checks** | The rules above run on the extracted values. Derived values such as DSCR are computed in code, never by the LLM. | Deterministic via `check_policy` | Pass/fail/conflict for each rule, with the inputs used |
| **Routing** | The orchestrator proposes a state change. A deterministic routing guard confirms it is allowed. | LLM proposes, code decides | New file state + cited reason |
| **Actions** | Update the loan origination system (LOS), send a chase message, or open a review task. | Tools: `update_los`, `request_missing_docs`, `escalate_to_human` | System updates + audit entries |

## 3. Routing as revisitable state

Every loan file carries one current state plus a history of transitions.

| State | Meaning | Allowed next states |
|---|---|---|
| `received` | Documents arrived, not yet processed | `classifying` |
| `classifying` / `extracting` / `policy_check` | Agent is working | Next processing step, or `human_review` on error |
| `underwriting_ready` | Complete, verified, all rules pass | `classifying` (late document), handoff |
| `customer_chase` | Waiting on the customer | `classifying` (new docs), `human_review` (SLA expired) |
| `human_review` | Waiting on an analyst | `extracting`, `customer_chase`, `underwriting_ready`, `withdrawn` |
| `withdrawn` | Closed by an analyst | None |

**Routing priority** when several conditions apply at once:

1. **Human review** if any critical field is below its confidence threshold, any hard rule fails, or rules conflict.
2. **Customer chase** if the only problems are missing, expired, or unreadable documents.
3. **Underwriting-ready** only if everything passes.

If a file is both missing a document and has a low-confidence critical field, it goes to human review. The analyst can then trigger the chase. This keeps the agent from sending a customer request based on data it isn't sure about.

## 4. Missing-document chase loop

```mermaid
sequenceDiagram
    participant A as Agent
    participant C as Customer
    participant Q as Scheduler / Queue
    participant H as Analyst
    A->>C: Chase message (Day 0) listing specific missing items
    A->>Q: Schedule reminder
    Q->>A: Day 3: no response
    A->>C: Reminder 1
    Q->>A: Day 7: no response
    A->>C: Reminder 2 (final notice wording)
    Q->>A: Day 10: no response
    A->>H: escalate_to_human (SLA expired)
    C-->>A: Documents arrive (any time)
    A->>A: Cancel pending reminders, re-enter classification
```

- **Re-entry:** when new documents arrive, the file returns to `classifying`. Only the new documents are classified and extracted, then the whole file is re-checked against policy. Earlier results stay in place unless a new document replaces them.
- **Partial responses:** if the customer sends some of the missing items, the next message lists only what is still missing. The SLA clock does not restart.
- **Idempotency:** each chase message has a key (`loan_file_id` + list of missing items + attempt number), so a retry never sends the same message twice.
- **Message safety:** chase messages come from approved templates. The LLM only fills in the list of missing items and a short plain-language explanation. A compliance check runs before sending (see Guardrails).
- **Timings are placeholders.** Day 3, 7, and 10 should be configurable per product.

## 5. Tool-calling architecture

```mermaid
flowchart LR
    subgraph Ingest
        E[Email intake] --> I[Ingest service]
        P[Portal upload] --> I
    end
    I --> QU[(Work queue)]
    QU --> O[LLM orchestrator]
    O -->|tool calls| G{Tool gateway:<br/>allowlist + schema validation}
    G --> T1[classify_document]
    G --> T2[extract_fields]
    G --> T3[check_policy]
    G --> T4[request_missing_docs]
    G --> T5[update_los]
    G --> T6[escalate_to_human]
    T3 --> R[(Policy rules)]
    T4 --> M[Messaging service]
    T5 --> L[(Mock LOS)]
    T6 --> HQ[(Review queue)]
    G --> OB[(Trace + audit log)]
    S[Scheduler] -->|chase timers| QU
```

**How it runs:** one orchestrator run handles one loan file event (new file, new documents, timer fired, or analyst action). The orchestrator is an LLM with a system prompt that describes the goal, the boundaries, and the tools. It can only act by calling tools. Every call goes through a **tool gateway** that checks the tool is on the allowlist, validates the arguments against a schema, applies guardrails, and logs the call.

### Model, skills, and observability (decided)

- **Skills, one file per stage that uses the model:**

  | Skill file | Stage | Notes |
  |---|---|---|
  | `skills/classification.md` | Classification | Document types, duplicate and irrelevant-attachment rules |
  | `skills/extraction.md` | Extraction | One schema subsection for each document type (tax return, bank statement, P&L, ID, etc.) |
  | `skills/chase_drafting.md` | Chase message drafting | Fills approved templates only |
  | `skills/review_summary.md` | Review summary | Writes the analyst handoff summary with citations |

  - **Policy checks and routing are not skills.** They stay as deterministic code.
  - **The harness picks the skill, not the model.** The harness loads the matching skill from plain config, keyed by event type. For example, a `new_documents` event loads classification and then extraction, and an escalation loads review summary. The model never chooses which skill runs.
- **Model:** Claude 5.5 is the orchestrator LLM. The exact variant is still to be chosen. The API key is a **placeholder**: it will be supplied later through an environment variable (for example, `ANTHROPIC_API_KEY`) and is never committed to the repo.
- **Observability stack:** OpenTelemetry. Spans go out through an OTLP exporter, either to the console or to a local collector by default. No vendor backend is required.
- **Turn-by-turn reasoning trace:** each model step returns a structured object, not free-form prose:
  - `observation`: what the model saw in the event context, file state, and latest tool result
  - `conclusion`: what it decided, citing fields and rule IDs
  - `next_tool_call`: tool name and arguments, or a close-out with a proposed state
- **Span structure:**

  ```text
  orchestrator.run        (loan_file_id, run_id, event_type, final_state, outcome)
  ├── model.step[1]       (observation, conclusion, next_tool_call, model, tokens, latency)
  │   └── tool.call       (tool_name, args hash, guardrail_result, outcome)
  ├── model.step[2]
  │   └── tool.call
  └── state.commit        (proposed_state, routing_guard_result)
  ```

  Each model step is its own span. The tool result that follows is a child span, so every loan-file event produces one auditable chain from observation to decision to action.
- **What "chain-of-thought level" means here:** we log the model's structured reasoning output, which is the record compliance can audit. We do not depend on raw hidden reasoning tokens. If extended thinking is turned on, its summary can be attached to the span as an extra attribute.

### Tool allowlist

| Tool | Type | Input (sketch) | Output (sketch) | Side effects |
|---|---|---|---|---|
| `classify_document` | LLM | `document_id` | `doc_type`, `confidence`, `notes` | None |
| `extract_fields` | LLM + code cross-check | `document_id`, `doc_type` | Fields with `value`, `confidence`, `source` | None |
| `check_policy` | Deterministic code | `loan_file_id` | Results for each rule: `pass` / `fail` / `conflict`, inputs used | None |
| `request_missing_docs` | Template + LLM fill | `loan_file_id`, `missing_items[]` | `message_id`, `scheduled_reminders` | Sends message to the customer |
| `update_los` | Deterministic | `loan_file_id`, `field_updates`, `state` | `los_record_version` | Writes to the mock LOS |
| `escalate_to_human` | Deterministic | `loan_file_id`, `reason_code`, `summary`, `citations[]` | `review_task_id` | Creates a review task |

There is deliberately **no approve, decline, or price tool**. The agent cannot make a credit decision because the capability doesn't exist.

### Example structured output (extraction, abbreviated)

```json
{
  "loan_file_id": "LF-2026-00417",
  "business_name": {
    "value": "Pinecrest Bakery LLC",
    "confidence": 0.98,
    "source": {"document_id": "D-003", "page": 1}
  },
  "annual_revenue_2025": {
    "value": 1240000,
    "confidence": 0.71,
    "source": {"document_id": "D-005", "page": 2},
    "conflicts_with": [{"document_id": "D-007", "value": 1190000}]
  },
  "requested_amount": {
    "value": 350000,
    "confidence": 0.99,
    "source": {"document_id": "D-001", "page": 1}
  }
}
```

### Storage (decided)

The demo uses **SQLite plus a local folder**. The point of the demo is the agent loop, not the database, so storage is kept as simple as possible.

| What | Where (demo) | Notes |
|---|---|---|
| Loan file state | SQLite: current state on the loan file record, plus a transition-history table | One row per transition: from, to, reason, `run_id`, timestamp |
| Raw documents | Local folder, one subfolder per application ID | SQLite stores metadata only: path, type, hash, received time |
| Work queue | SQLite table | Events (`new_file`, `new_documents`, `timer_fired`, `analyst_action`) with status `queued` / `running` / `done` |
| Review queue | SQLite table | Escalated files with reason code, summary, citations, and analyst action |
| Trace and audit log | SQLite, append-only tables | Audit entries are never updated or deleted. OpenTelemetry spans are also exported over OTLP. |

**Path to production:** SQLite maps one-to-one to Postgres or Cloud SQL. The same tables move over unchanged, and the local folder becomes object storage.

## 6. Guardrails

| Guardrail | Where it runs | What it prevents |
|---|---|---|
| **Tool allowlist** | Tool gateway | The orchestrator calling anything outside the six tools |
| **Schema validation** | Tool gateway, on every input and output | Malformed arguments or extractions. Invalid output is retried once with the error, then escalated. |
| **Confidence thresholds** | Before `check_policy` and any side-effect tool | Acting on uncertain data. Placeholder thresholds: critical fields (amount, revenue, debt, ownership, tax ID) ≥ 0.95; other fields ≥ 0.85. Anything below goes to human review. |
| **Cross-document consistency** | After extraction | Accepting a value when two documents disagree by more than a tolerance (for example, revenue off by more than 2%) |
| **Deterministic math** | `check_policy` | The LLM computing DSCR or other ratios |
| **Routing guard** | Before any state change | Transitions not allowed by the state table, and underwriting-ready with any open exception |
| **Chase message checks** | `request_missing_docs` | Off-template wording, promises about approval, requests for unnecessary personal information. Messages that fail are held for review. |
| **Idempotency keys** | Side-effect tools | Duplicate messages or duplicate LOS writes on retry |
| **No credit-decision tool** | Design | Approve or decline by the agent |
| **Prompt-injection handling** | Classification and extraction | Instructions hidden in uploaded documents. Document text is treated as data, never as instructions. |

## 7. Observability

- **Per-run trace (keyed by `run_id`, grouped by `loan_file_id`):** every LLM call (prompt version, model, tokens, latency, cost), every tool call (arguments, result, guardrail outcome), and every state transition.
- **Audit log (for compliance):** one plain-language entry for each decision. It records what changed, why, which rule or field drove it, and the source document and page. Entries are append-only and readable without engineering help.
- **Metrics:**
  - Straight-through rate (files that reach underwriting-ready with no human touch)
  - Escalation rate by reason code
  - Chase response time and SLA breach rate
  - Intake cycle time (received to underwriting-ready)
  - Extraction accuracy against a labeled set of fake files
  - Cost per file (tokens + compute)
- **Alerts (placeholder):** escalation rate spikes, schema-failure rate above threshold, chase SLA breaches.
- **Demo implementation:** OpenTelemetry spans (see "Model, skills, and observability" in section 5), exported over OTLP to the console or a local collector, plus a summary table. A hosted backend is optional.

## 8. Where rules, the LLM, and people each sit

| Concern | Deterministic code | LLM | Human |
|---|---|---|---|
| Reading messy documents | | ✓ | Corrects low-confidence fields |
| Ratios and eligibility | ✓ | | Handles conflicts and exceptions |
| Choosing the next action | Routing guard has final say | Proposes | Resolves escalations |
| Customer messages | Templates + checks | Fills in specifics | Reviews held messages |
| Credit decision | | | ✓ (outside agent scope) |

## 9. Demo UI (planned, not built)

> Spec only. No UI code exists yet. A single page with five panels, fed by one mocked run per loan-file event.

**Mocked model calls.** Every skill returns a realistic, schema-valid structured output from a fixture: observation, conclusion, next tool call, and the tool's result. The full flow can be demoed without the Claude API key. Swapping in the real Claude 5.5 call should not change anything the UI shows. Policy checks and routing run as the real deterministic code, even in the demo.

### 9.1 Document drop zone (ingest trigger)

- Drag and drop or pick a **PDF or JPEG**. Multiple files are allowed.
- On drop, the ingest step assigns an **application ID** (for example, `LF-2026-00417`), or attaches the files to an existing ID if one is selected. It also assigns a `run_id`.
- The file shows up in a **work queue** list with its event type (`new_file` or `new_documents`), timestamp, and status (`queued` → `running` → final state).
- Preset buttons load fake packages that hit each path: a clean file, a missing pay stub or bank statement, a low-confidence or conflicting revenue figure, and a borderline DSCR (the P-03 vs P-07 conflict).

### 9.2 Live orchestrator run

A vertical timeline for the selected run that updates step by step:

- **Skill loaded:** which skill file the harness picked and the config entry that selected it (for example, `new_documents → [classification, extraction]`).
- **Tool call:** the single tool that skill exposes, with its arguments, result, and guardrail outcome (schema valid, confidence above threshold, and so on). Low-confidence fields are highlighted along with their source document and page.
- **Policy checks:** a table of rule IDs **P-01 to P-07**, each showing pass, fail, or conflict and the input values used (for example, DSCR 1.18 from revenue and debt service).
- **Routing decision:** the proposed state, the routing guard's verdict, the committed state (underwriting-ready, customer chase, or human review), and the cited reason.

### 9.3 Chase loop

- A horizontal timeline with markers at **Day 0** (first request), **Day 3** (reminder 1), **Day 7** (final-notice reminder), and **Day 10** (escalate to human, SLA expired).
- A simulated clock: "advance one day" and "jump to next marker" buttons, so the demo doesn't wait in real time.
- A **"Customer sends documents"** button usable at any point. It accepts all or some of the missing items. It shows pending reminders being canceled, the file re-entering classification, and a partial response shrinking the missing-items list without restarting the clock.
- Shows the drafted chase message and its compliance check result.

### 9.4 Human review queue

- A list of escalated files showing the **reason code** (low confidence, policy conflict, hard rule failure, SLA expired), time in queue, and application ID.
- The detail view shows the review summary from the review-summary skill, with **citations** linking to the source document and page and to the rule IDs.
- Analyst actions from the state table: correct fields (back to extraction), request documents (back to chase), clear the exception (underwriting-ready), or withdraw. Each action is a new event that appears in the work queue.

### 9.5 OpenTelemetry trace panel

- A waterfall view for each run, following the span structure in section 5: `orchestrator.run` → `model.step[n]` → `tool.call`, then `state.commit`.
- Clicking a `model.step` span shows its structured reasoning: **observation, conclusion, next tool call**. Also shown: model name (mocked), tokens, latency, and the attributes `loan_file_id`, `run_id`, `event_type`, `tool_name`, and `outcome`.
- Every run for one application ID is grouped, so the chase and re-entry history reads as one auditable chain.
- In the demo, spans are created in the browser or a local process and shown in this panel. OTLP export to the console or a local collector is optional.

## 10. Open questions for review

- Are the confidence thresholds and chase timings reasonable, or should they be configurable per field and product?
- Should analysts be able to edit the agent's chase message before it's sent, or only approve or reject it?
- Should the orchestrator be an LLM at all, or a fixed state machine that uses the LLM only for classification, extraction, and drafting? (Simpler and more auditable, but a weaker tool-calling demo.)
- Implementation stack is partly decided: Claude 5.5 as the model and OpenTelemetry for tracing. Still open: language and framework, the exact Claude 5.5 variant, and the API key (placeholder).
