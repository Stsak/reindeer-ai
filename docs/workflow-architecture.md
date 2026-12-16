# Workflow & Architecture — Loan Intake Agent (First Pass)

> Fake data only. Describes the design as implemented in this repo (`app/`, `ui/`, `skills/`).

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
| **Trigger** | A portal upload or preset package creates or updates a loan file (demo ingest; no email mailbox). Attachments attach to an existing application ID when selected, or open a new file. | Deterministic (ingest in the harness) | `loan_file_id`, `run_id`, raw documents |
| **Classification** | Each document is labeled (tax return, bank statement, ID, etc.) with a confidence score. Duplicates and irrelevant attachments are flagged. | LLM via `classify_document` | Document type + confidence for each document |
| **Extraction** | Fields are extracted into a fixed schema. Each field gets a value, a confidence score, and a source reference (document, page, snippet). Values that appear in several documents are cross-checked. | LLM via `extract_fields`, plus deterministic cross-checks | `ExtractedApplication` with a confidence for each field |
| **Policy checks** | The rules above run on the extracted values. Derived values such as DSCR are computed in code, never by the LLM. | Deterministic harness step (`policy.check` span calling `policy.check_policy`) — not a model tool | Pass/fail/conflict for each rule, with the inputs used |
| **Routing** | The model proposes a state change. A deterministic routing guard confirms the required state and overrides the proposal when they disagree. | LLM proposes, code decides | New file state + cited reason |
| **Actions** | Send a chase message or open a review task via tools; write the mock LOS record and audit entry when the harness commits state. | Tools: `request_missing_docs`, `escalate_to_human`. LOS write is inline on `state.commit` (not a tool). | System updates + audit entries |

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
        P[Portal upload / presets] --> I[Ingest]
    end
    I --> QU[(Work queue)]
    QU --> O[Harness orchestrator]
    O -->|skill tool calls| G{Allowlist + schema validation}
    G --> T1[classify_document]
    G --> T2[extract_fields]
    G --> T4[request_missing_docs]
    G --> T6[escalate_to_human]
    O -->|deterministic| PC[policy.check_policy]
    PC --> R[(Policy rules)]
    O -->|on state.commit| L[(Mock LOS)]
    T4 --> M[Messages table]
    T6 --> HQ[(Review queue)]
    G --> OB[(SQLite spans + audit log)]
    O --> OB
    S[Simulated clock] -->|chase timers| QU
```

**How it runs:** one orchestrator run handles one loan file event (new file, new documents, timer fired, or analyst action). The **harness** picks the skill from config and drives the loop. Where a skill uses the model, the model may only call that skill's allowed tool. Every tool call goes through an **allowlist + schema check**, guardrails, and span logging. Policy evaluation and LOS writes are harness-owned, not tool calls.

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
- **Model:** Claude Sonnet 5.5 (`ANTHROPIC_MODEL`, default `claude-sonnet-5-5`) when `ANTHROPIC_API_KEY` is set in `.env`. Without a key (or on API failure, or when switched to Mock via the Settings tab / `POST /api/settings`), the harness falls back to the deterministic mock model. The key is never committed to the repo.
- **Observability stack:** OpenTelemetry SDK with a custom **SQLite span exporter**. Spans are persisted in the `spans` table and shown in the demo UI. There is no OTLP exporter in this demo.
- **Turn-by-turn reasoning trace:** each model step returns a structured object, not free-form prose:
  - `observation`: what the model saw in the event context, file state, and latest tool result
  - `conclusion`: what it decided, citing fields and rule IDs
  - `next_tool_call`: tool name and arguments, or a close-out with a proposed state
- **Span structure:**

  ```text
  orchestrator.run        (loan_file_id, run_id, event_type, final_state, outcome)
  ├── skill.load          (skill, tool, config_key)
  ├── model.step[n]       (observation, conclusion, next_tool_call, system_prompt, user_prompt, raw_response, model, source, tokens, latency)
  │   └── tool.call       (tool_name, args, guardrail_result, outcome)
  ├── policy.check        (results, flags, missing)     # harness, not a tool
  ├── routing.guard       (proposed_state, required_state, verdict, reasons)
  └── state.commit        (from_state, to_state, reason, los_version)
  ```

  Each `model.step` span wraps the model invocation itself—capturing real latency alongside the full prompt and raw response—and the tool result that follows is a child span, so every loan-file event produces one auditable chain from observation to decision to action.
- **What "chain-of-thought level" means here:** we log the model's structured reasoning output, which is the record compliance can audit. We do not depend on raw hidden reasoning tokens. If extended thinking is turned on, its summary can be attached to the span as an extra attribute.

### Tool allowlist

Model-callable tools (skill allowlist). Policy and LOS are **not** on this list.

| Tool | Type | Input (sketch) | Output (sketch) | Side effects |
|---|---|---|---|---|
| `classify_document` | Multimodal LLM tool | `document_id` | `doc_type`, `confidence`, `notes`, `reader` | Reads PDF/JPEG natively in Live mode (filename in Mock) & updates document row |
| `extract_fields` | Multimodal LLM tool + schema check | `document_id`, `doc_type` | Fields with `value`, `confidence`, `source`, `reader` | Reads PDF/JPEG natively in Live mode (fixtures in Mock) & updates document + fields |
| `request_missing_docs` | Template + LLM fill | `missing_items[]`, `explanation` | `message_id`, compliance, sent flag | Inserts chase message (idempotent) |
| `escalate_to_human` | Deterministic | `reason_codes[]`, `summary`, `citations[]` | `review_task_id` | Creates a review task |

**Harness-owned (not tools):**

| Step | Where | What it does |
|---|---|---|
| `policy.check_policy` | `app/policy.py`, invoked from harness `evaluate` / `policy.check` span | Pass/fail/conflict for P-01–P-07 with inputs used |
| Mock LOS write | Inline on harness `state.commit` | Inserts a versioned `los_records` row for the new state and field snapshot |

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
| Trace and audit log | SQLite, append-only tables | Audit entries and OpenTelemetry spans are never updated or deleted. Spans are written by the SQLite span exporter (no OTLP in this demo). |

**Path to production:** SQLite maps one-to-one to Postgres or Cloud SQL. The same tables move over unchanged, and the local folder becomes object storage.

## 6. Guardrails

| Guardrail | Where it runs | What it prevents |
|---|---|---|
| **Tool allowlist** | Skill runner | The model calling anything outside the skill's single allowed tool |
| **Schema validation** | Skill runner, on model step and tool args | Malformed steps or wrong tool/args. Failure raises a harness guardrail (no retry-once); the run can escalate to human review. |
| **Stage completion & action preconditions** | `app/harness.py` (`on_documents` / `on_analyst`) | Halts with `HARNESS_GUARDRAIL` if classification exits with `status='new'` docs, extraction exits with unextracted non-`other` docs, or `request_docs` runs with no missing items (and drafts the chase message before committing `customer_chase`). |
| **Confidence thresholds** | Deterministic `policy.flags` before routing | Acting on uncertain data. Thresholds: critical fields (amount, revenue, debt, ownership, tax ID) ≥ 0.95; other fields ≥ 0.85. Anything below drives human review. |
| **Cross-document consistency** | After extraction | Accepting a value when two documents disagree by more than a tolerance (for example, revenue off by more than 2%) |
| **Deterministic math** | `policy.check_policy` | The LLM computing DSCR or other ratios |
| **Routing guard** | Before commit | Required state from policy/flags wins over the model's proposal; illegal transitions are rejected |
| **Chase message checks** | `request_missing_docs` | Off-template wording, promises about approval, requests for unnecessary personal information. Messages that fail are held (not sent). |
| **Idempotency keys** | Chase messages | Duplicate messages on retry (`app_id` + missing items + attempt) |
| **No credit-decision tool** | Design | Approve or decline by the agent |
| **Prompt-injection handling** | Classification and extraction | Instructions hidden in uploaded documents. Document text is treated as data, never as instructions. |

## 7. Observability

- **Per-run trace (keyed by `run_id`, grouped by `loan_file_id`):** every model step (model, source live/mock, estimated tokens, latency), every tool call (arguments, result, guardrail outcome), policy/routing spans, and every state transition.
- **Audit log (for compliance):** one plain-language entry for each decision. It records what changed, why, which rule or field drove it. Entries are append-only.
- **Dashboard metrics (demo UI):** runs completed, avg tool calls and model steps per run, model latency, skills used, state/scenario/outcome distributions, primary model, estimated token totals, and estimated cost per run/step (from span `tokens` at a blended Sonnet rate).
- **Demo implementation:** OpenTelemetry spans written to SQLite (see section 5) and rendered in the Observability tab waterfall and the Dashboard tab. No OTLP exporter and no hosted backend in this demo.

## 8. Where rules, the LLM, and people each sit

| Concern | Deterministic code | LLM | Human |
|---|---|---|---|
| Reading messy documents | | ✓ | Corrects low-confidence fields |
| Ratios and eligibility | ✓ | | Handles conflicts and exceptions |
| Choosing the next action | Routing guard has final say | Proposes | Resolves escalations |
| Customer messages | Templates + checks | Fills in specifics | Reviews held messages |
| Credit decision | | | ✓ (outside agent scope) |

## 9. Demo UI (built)

> Implemented as `ui/index.html`, served by `python3 -m app.server`. Four tabs — **Work queue**, **Observability**, **Dashboard**, and **Settings** — in a clean light-mode Loan Analyst Workbench fed by the live harness over HTTP (`/api/*`).

**Model calls.** With no API key, every skill returns a realistic, schema-valid structured output from the mock model: observation, conclusion, next tool call, and the tool's result. With `ANTHROPIC_API_KEY` set, Claude Sonnet 5.5 is used; on failure the mock path is used. Policy checks and routing always run as the real deterministic code.

### 9.1 Document drop zone (ingest trigger)

- Collapsed `+ New application` ingest strip lets analysts drag and drop or pick **PDF, JPEG, or `.zip`** application packets (such as the metadata-free documents in `sample_docs/`, read directly by Claude via multimodal `document`/`image` inputs in Live mode) or launch preset scenarios.
- On drop, the ingest step assigns an **application ID** (for example, `LF-2026-00417`), or attaches the files to an existing ID if one is selected. It also assigns a `run_id`.
- Loan files appear in the sticky `Queue` rail with scenario, state, and status filter pills (`All`, `Review`, `Chase`, `Ready`); top-bar simulated clock and `Reset` controls (`Day N`, `+1d`, `Next`, `Reset`) manage time and resets globally. Queue events are processed synchronously by the harness (`queued` → `running` → `done`).
- Preset buttons load fake packages that hit each path: clean, missing documents, low-confidence / conflicting revenue, borderline DSCR (P-03 vs P-07), and mixed missing-doc + policy failure.

### 9.2 Live orchestrator run

On the Observability tab, a vertical step list for the selected run:

- **Skill loaded:** which skill file the harness picked and the config entry that selected it (for example, `new_documents → [classification, extraction]`).
- **Tool call:** the single tool that skill exposes, with its arguments, result, and guardrail outcome. Low-confidence fields are highlighted on the Work tab with source document and page.
- **Policy checks:** a table of rule IDs **P-01 to P-07**, each showing pass, fail, conflict, or n/a and the input values used (for example, DSCR from revenue and debt service).
- **Routing decision:** the proposed state, the routing guard's verdict, the committed state (underwriting-ready, customer chase, or human review), and the cited reason.

### 9.3 Chase loop

- A horizontal timeline with markers at **Day 0** (first request), **Day 3** (reminder 1), **Day 7** (final-notice reminder), and **Day 10** (escalate to human, SLA expired).
- A simulated clock: "advance one day" and "jump to next marker" buttons, so the demo doesn't wait in real time.
- **Customer sends** checkboxes for the remaining missing items. Partial responses shrink the missing-items list without restarting the chase clock; pending reminders are canceled and the file re-enters classification.
- Shows the drafted chase message and its compliance check result.

### 9.4 Human review / analyst actions

- Action-first `Needs analyst review` banner at the top of escalated cases surfaces reason codes, review summary, only the applicable analyst actions (`Confirm flagged fields`, `Request missing docs`, `Clear exception`, `Withdraw`), and collapsed `Citations (N)` linking to source documents/pages and rule IDs. Each action is a new work-queue event.
- Case details lead with a 5-tile financial snapshot (`Loan`, `DSCR`, `Revenue / NOI`, `FICO`, `LTV`), an inline `Policy` table (**P-01** to **P-07**, marking cleared exceptions after override), and a `Trace →` shortcut straight to Observability.

### 9.5 OpenTelemetry trace panel

- A single-line waterfall view with real-latency durations for each run, following the span structure in section 5: `orchestrator.run` → `skill.load` / `model.step[n]` → `tool.call`, plus `policy.check`, `routing.guard`, and `state.commit`. Parent tiers (`orchestrator.run`, `skill.load`, and `model.step` with tool children) are collapsible via disclosure toggles and `Collapse skills` / `Expand all` controls.
- Clicking a `model.step` span shows its structured reasoning (**observation, conclusion, next tool call**) alongside collapsible `Output` and `Rules (7)` sections and a collapsible `Prompt & response` drawer (`System prompt`, collapsed `User context`, formatted JSON `Model response`). Also shown: model name, source (live/mock), tokens, latency, and attributes such as `loan_file_id`, `run_id`, and `outcome`.
- Runs for one application ID are selectable from a run dropdown, so chase and re-entry history reads as one auditable chain.
- Spans come from the server-side OpenTelemetry pipeline into SQLite; the UI reads them via `/api/run`. There is no OTLP export in this demo.

### 9.6 Dashboard

- Aggregates runs, skills, latency, state/scenario/outcome distributions, primary model, span token totals, and estimated cost per run and per step.
- Recent runs show model, source, tokens, and estimated cost, and click directly into Observability.

### 9.7 Settings

- Runtime control bar provides a `Live` / `Mock` model toggle, override status badge (`Base` / `N edited`), and `Reset overrides` backed by `GET` and `POST /api/settings`.
- Collapsible file directory lets you inspect `skills/` (all four skill prompts plus `skills/config.json`), `prompts/` (routing system prompt), and `tools/` (`All tools (4)` read-only Python handler functions in `app/tools.py` alongside JSON input schemas, plus collapsible `app/policy.py` and `app/harness.py` harness-owned handlers).
- In-memory prompt editor (`Apply` / `Revert`) modifies prompts for subsequent runs without writing files on disk, allowing live demonstrations of prompt changes and harness guardrails.

## 10. Open questions for review

- Are the confidence thresholds and chase timings reasonable, or should they be configurable per field and product?
- Should analysts be able to edit the agent's chase message before it's sent, or only approve or reject it?
- Should the orchestrator be an LLM at all, or a fixed state machine that uses the LLM only for classification, extraction, and drafting? (Simpler and more auditable, but a weaker tool-calling demo.)
- Stack in this demo: Python stdlib HTTP server + SQLite harness, Claude Sonnet 5.5 when keyed, OpenTelemetry spans to SQLite. Still open for a production path: hosting, Postgres/object storage, and whether to add OTLP export.
