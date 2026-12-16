# reindeer-ai

Reindeer AI Solution Engineer take-home: regional-bank **loan intake** agent with missing-document chase.

Fake data only. The agent prepares, checks, chases, and routes — it never approves or declines credit.

## What's in the repo

| Path | Role |
|---|---|
| `app/` | SQLite harness, policy, tools, OTel→SQLite tracing, Claude/mock model, HTTP demo server |
| `skills/` | Harness-selected skill prompts (`classification`, `extraction`, `chase_drafting`, `review_summary`) + `config.json` |
| `ui/` | Four-tab light-mode Loan Analyst Workbench (Work queue, Observability, Dashboard, Settings) |
| `sample_docs/` | Ready-to-drop happy & unhappy loan ZIP packets and individual PDFs/JPEGs |
| `docs/workflow-architecture.md` | Workflow, architecture, and UI description (aligned with the code) |
| `docs/verification.md` | Semantic eval checklist and verification results |

## Run

```bash
pip install -r requirements.txt
# optional: ANTHROPIC_API_KEY and ANTHROPIC_MODEL=claude-sonnet-5-5 in .env
python3 -m app.server 8000
```

Open http://localhost:8000/

## Design notes (as built)

- **Policy** (`policy.check_policy`) and **mock LOS writes** run in the harness — they are not model tools.
- Model tools (`classify_document`, `extract_fields`, `request_missing_docs`, `escalate_to_human`) are locked one tool per skill. In **Live** mode, `classify_document` and `extract_fields` send the raw PDF or JPEG bytes directly to Claude (`type: "document"` / `"image"`) with no embedded metadata.
- **Tracing:** OpenTelemetry spans exported to SQLite (no OTLP in this demo), capturing per-step `system_prompt`, `user_prompt`, and `raw_response` with a collapsible trace waterfall.
- **Settings:** Built-in directory for `skills/`, `prompts/`, and `tools/` (showing read-only Python handler functions alongside JSON schemas), an in-memory `Live` / `Mock` model toggle, and runtime prompt editing with `Reset overrides` (no files on disk are modified).
- Without an API key (or when toggled to Mock), the deterministic mock model and filename/fixture fallbacks drive the full flow.
