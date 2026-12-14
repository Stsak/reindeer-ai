import base64
import inspect
import io
import json
import re
import sys
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from app import db, fixtures, harness, mock_model, policy, tools as tool_mod

conn = db.connect()
UI = db.ROOT / "ui" / "index.html"


def j(v):
    if isinstance(v, str) and v[:1] in "[{":
        try:
            return json.loads(v)
        except Exception:
            pass
    return v


def state(_):
    rows = db.rows(conn, "SELECT app_id, scenario, state, fields, missing, chase_day0, created_day FROM loan_files ORDER BY app_id DESC")
    files = []
    for f in rows:
        flds = j(f.pop("fields")) or {}
        files.append({**f, "missing": j(f["missing"]),
                      "business_name": policy.val(flds, "business_name"),
                      "requested_amount": policy.val(flds, "requested_amount")})
    return {"day": db.today(conn), "scenarios": {k: v["label"] for k, v in fixtures.SCENARIOS.items()},
            "labels": fixtures.LABELS, "config": harness.CONFIG,
            "files": files,
            "queue": db.rows(conn, "SELECT * FROM work_queue ORDER BY id DESC LIMIT 40"),
            "review": [{**r, "reason_codes": j(r["reason_codes"]), "citations": j(r["citations"])}
                       for r in db.rows(conn, "SELECT * FROM review_queue ORDER BY id DESC")]}


def file(q):
    a = q["app_id"][0]
    f = db.rows(conn, "SELECT * FROM loan_files WHERE app_id=?", a)[0]
    docs = db.rows(conn, "SELECT * FROM documents WHERE app_id=? ORDER BY doc_id", a)
    fields = j(f["fields"]) or {}
    doc_types = {d["doc_type"] for d in docs if d["status"] == "extracted"}
    runs = db.rows(conn, "SELECT run_id, attrs, start_ns FROM spans WHERE app_id=? AND name='orchestrator.run' "
                         "ORDER BY start_ns", a)
    return {"file": {**f, "fields": fields, "missing": j(f["missing"])},
            "policy": policy.check_policy(fields, doc_types),
            "documents": docs,
            "transitions": db.rows(conn, "SELECT * FROM transitions WHERE app_id=? ORDER BY id", a),
            "messages": [{**m, "compliance": j(m["compliance"])}
                         for m in db.rows(conn, "SELECT * FROM messages WHERE app_id=? ORDER BY id", a)],
            "timers": db.rows(conn, "SELECT * FROM work_queue WHERE app_id=? AND event_type='timer_fired' ORDER BY id", a),
            "audit": db.rows(conn, "SELECT * FROM audit_log WHERE app_id=? ORDER BY id", a),
            "runs": [{"run_id": r["run_id"], **json.loads(r["attrs"])} for r in runs]}


def run(q):
    spans = db.rows(conn, "SELECT * FROM spans WHERE run_id=? ORDER BY start_ns", q["run_id"][0])
    return [{**s, "attrs": {k: j(v) for k, v in json.loads(s["attrs"]).items()}} for s in spans]


# Anthropic Sonnet list rates ($ / 1M tokens). Spans store a single estimated `tokens`
# total (no in/out split), so cost uses a 50/50 blend of input+output rates.
RATE_IN = 3.0
RATE_OUT = 15.0
RATE_BLEND = (RATE_IN + RATE_OUT) / 2  # $9 / 1M tokens


def _usd(tokens):
    return round((tokens or 0) / 1_000_000 * RATE_BLEND, 6)


def dashboard(_):
    runs = db.rows(conn, "SELECT app_id, run_id, attrs FROM spans WHERE name='orchestrator.run' ORDER BY start_ns")
    steps = db.rows(conn, "SELECT run_id, attrs FROM spans WHERE name='model.step'")
    tools = db.rows(conn, "SELECT attrs FROM spans WHERE name='tool.call'")
    files = db.rows(conn, "SELECT state, scenario FROM loan_files")
    lat, skills, by_skill = [], {}, {}
    models, sources = {}, {}
    by_run = {}
    total_tokens = 0
    for r in steps:
        a = j(r["attrs"])
        if a.get("latency_ms") is not None:
            lat.append(a["latency_ms"])
        sk = a.get("skill") or "?"
        skills[sk] = skills.get(sk, 0) + 1
        by_skill.setdefault(sk, []).append(a.get("latency_ms"))
        m = a.get("model") or "?"
        models[m] = models.get(m, 0) + 1
        src = a.get("source") or "?"
        sources[src] = sources.get(src, 0) + 1
        tok = int(a.get("tokens") or 0)
        total_tokens += tok
        rid = r["run_id"] or a.get("run_id")
        bucket = by_run.setdefault(rid, {"tokens": 0, "steps": 0, "models": {}, "sources": {}})
        bucket["tokens"] += tok
        bucket["steps"] += 1
        bucket["models"][m] = bucket["models"].get(m, 0) + 1
        bucket["sources"][src] = bucket["sources"].get(src, 0) + 1
    states, scenarios, outcomes = {}, {}, {}
    for f in files:
        states[f["state"]] = states.get(f["state"], 0) + 1
        scenarios[f["scenario"] or "upload"] = scenarios.get(f["scenario"] or "upload", 0) + 1
    for r in runs:
        o = j(r["attrs"]).get("outcome") or "?"
        key = "ok" if o == "ok" else ("guardrail" if str(o).startswith("guardrail") else o)
        outcomes[key] = outcomes.get(key, 0) + 1
    n_runs = len(runs)
    n_steps = len(steps)
    total_cost = _usd(total_tokens)

    def primary(counter):
        return max(counter, key=counter.get) if counter else None

    recent = []
    for r in runs[-12:][::-1]:
        a = j(r["attrs"])
        b = by_run.get(r["run_id"], {"tokens": 0, "steps": 0, "models": {}, "sources": {}})
        recent.append({
            "app_id": r["app_id"], "run_id": r["run_id"], **a,
            "model": primary(b["models"]),
            "source": primary(b["sources"]),
            "tokens": b["tokens"],
            "model_steps": b["steps"],
            "est_cost_usd": _usd(b["tokens"]),
        })
    return {
        "day": db.today(conn),
        "runs_completed": n_runs,
        "avg_tool_calls_per_run": round(len(tools) / n_runs, 2) if n_runs else 0,
        "avg_model_steps_per_run": round(n_steps / n_runs, 2) if n_runs else 0,
        "skills_used": skills,
        "skill_latency_avg_ms": {
            k: round(sum(x for x in v if x is not None) / max(1, len([x for x in v if x is not None])), 1)
            for k, v in by_skill.items()},
        "model_latency": {"avg_ms": round(sum(lat) / len(lat), 1) if lat else None,
                          "max_ms": round(max(lat), 1) if lat else None,
                          "min_ms": round(min(lat), 1) if lat else None, "n": len(lat)},
        "models": models,
        "model_sources": sources,
        "primary_model": primary(models),
        "tokens": {
            "total": total_tokens,
            "avg_per_step": round(total_tokens / n_steps, 1) if n_steps else 0,
            "avg_per_run": round(total_tokens / n_runs, 1) if n_runs else 0,
        },
        "cost": {
            "est_total_usd": total_cost,
            "avg_per_run_usd": round(total_cost / n_runs, 6) if n_runs else 0,
            "avg_per_step_usd": round(total_cost / n_steps, 6) if n_steps else 0,
            "rate_in_per_mtok": RATE_IN,
            "rate_out_per_mtok": RATE_OUT,
            "rate_blend_per_mtok": RATE_BLEND,
            "note": "Estimated from span `tokens` at Sonnet blend ($3 in + $15 out)/2 per 1M tok",
        },
        "state_distribution": states,
        "scenario_distribution": scenarios,
        "outcomes": outcomes,
        "recent_runs": recent,
    }


def _doc_overrides(raw):
    m = re.search(rb"^%REINDEER_FIELDS:(.+)$", raw[:4096], re.M)
    if not m:
        return {}
    try:
        v = json.loads(m.group(1))
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


def upload(b):
    files = []
    for f in b["files"]:
        name, raw = f["name"], base64.b64decode(f["data"])
        if name.lower().endswith(".zip"):
            try:
                zf = zipfile.ZipFile(io.BytesIO(raw))
            except zipfile.BadZipFile:
                raise ValueError(f"Invalid zip file: {name}")
            with zf:
                for info in zf.infolist():
                    if info.is_dir() or info.filename.startswith("__MACOSX/"):
                        continue
                    base = Path(info.filename).name
                    if base.startswith(".") or Path(base).suffix.lower() not in {".pdf", ".jpg", ".jpeg"}:
                        continue
                    data = zf.read(info)
                    files.append((base, data, _doc_overrides(data)))
        else:
            files.append((name, raw, _doc_overrides(raw)))
    if not files:
        raise ValueError("No supported PDF or JPEG files found in upload")
    return {"app_id": harness.ingest(conn, files, b.get("app_id") or None)}


def _base_prompts():
    base = {f"skills/{p.name}": p.read_text() for p in sorted((db.ROOT / "skills").glob("*.md"))}
    base["prompts/step_format"] = mock_model.STEP_FORMAT.strip()
    base["prompts/routing_proposal"] = mock_model.ROUTING_PROMPT
    return base


def settings(_):
    mock_model._client_or_none()
    has_key = bool(mock_model._load_env()[0])
    ov = mock_model.PROMPT_OVERRIDES
    files = []
    for p in sorted((db.ROOT / "skills").glob("*.md")):
        sk, pid = harness.SKILLS[p.stem], f"skills/{p.name}"
        base = p.read_text()
        files.append({
            "id": pid, "group": "skills/", "name": p.name, "kind": "skill",
            "tool": sk["tool"], "args": sk["args"], "editable": True,
            "events": [k for k, v in harness.CONFIG.items() if p.stem in v],
            "overridden": pid in ov, "content": ov.get(pid, base), "base_content": base,
        })
    sf_base, rp_base = mock_model.STEP_FORMAT.strip(), mock_model.ROUTING_PROMPT
    files.extend([
        {"id": "skills/config.json", "group": "skills/", "name": "config.json", "kind": "config", "editable": False,
         "desc": "Harness event-to-skill routing map (model never selects skills)",
         "overridden": False, "content": (db.ROOT / "skills" / "config.json").read_text()},
        {"id": "prompts/step_format", "group": "prompts/", "name": "step_format", "kind": "prompt", "editable": True,
         "desc": "Appended to every skill prompt in app/mock_model.py",
         "overridden": "prompts/step_format" in ov, "content": ov.get("prompts/step_format", sf_base), "base_content": sf_base},
        {"id": "prompts/routing_proposal", "group": "prompts/", "name": "routing_proposal", "kind": "prompt", "editable": True,
         "desc": "Inline system prompt for post-policy state proposals in app/mock_model.py",
         "overridden": "prompts/routing_proposal" in ov, "content": ov.get("prompts/routing_proposal", rp_base), "base_content": rp_base},
    ])
    tools = [{**t, "skills": [k for k, v in harness.SKILLS.items() if v["tool"] == t["name"]],
              "source_path": "app/tools.py", "code": inspect.getsource(tool_mod.TOOLS[t["name"]]).rstrip()}
             for t in mock_model.TOOL_SCHEMAS.values()]
    return {
        "model": mock_model.MODEL, "force_mock": mock_model.FORCE_MOCK, "has_api_key": has_key,
        "override_count": len(ov) + int(mock_model.FORCE_MOCK),
        "files": files, "tools": tools,
        "harness_owned": [
            {"name": "policy.check_policy", "source_path": "app/policy.py",
             "desc": "Deterministic rules P-01 to P-07 & DSCR math (app/policy.py)",
             "code": inspect.getsource(policy.check_policy).rstrip()},
            {"name": "state.commit (LOS write)", "source_path": "app/harness.py",
             "desc": "Inline versioned mock LOS record write on state transition (app/harness.py)",
             "code": inspect.getsource(harness.commit).rstrip()},
        ],
    }


def update_settings(b):
    if b.get("reset"):
        mock_model.FORCE_MOCK = False
        mock_model.PROMPT_OVERRIDES.clear()
    else:
        if "force_mock" in b:
            mock_model.FORCE_MOCK = bool(b["force_mock"])
        if "prompt_id" in b and "content" in b:
            pid, base = b["prompt_id"], _base_prompts()
            if pid in base:
                if b["content"] is None or b["content"] == base[pid]:
                    mock_model.PROMPT_OVERRIDES.pop(pid, None)
                else:
                    mock_model.PROMPT_OVERRIDES[pid] = b["content"]
    return settings(None)


GET = {"/api/state": state, "/api/file": file, "/api/run": run, "/api/dashboard": dashboard, "/api/settings": settings}
POST = {
    "/api/upload": upload,
    "/api/preset": lambda b: {"app_id": harness.load_scenario(conn, b["scenario"])},
    "/api/customer_docs": lambda b: {"app_id": harness.customer_sends(conn, b["app_id"], b["doc_types"])},
    "/api/analyst": lambda b: harness.analyst(conn, b["app_id"], b["action"]),
    "/api/advance": lambda b: harness.advance(conn, b.get("days")),
    "/api/reset": lambda b: globals().update(conn=db.reset()),
    "/api/settings": update_settings,
}


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            return self.send(200, UI.read_bytes(), "text/html")
        if u.path not in GET:
            return self.send(404, {"error": "not found"})
        self.send(200, GET[u.path](parse_qs(u.query)))

    def do_POST(self):
        u = urlparse(self.path)
        if u.path not in POST:
            return self.send(404, {"error": "not found"})
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or "{}")
        try:
            self.send(200, POST[u.path](body) or {"ok": True})
        except Exception as e:
            self.send(500, {"error": f"{type(e).__name__}: {e}"})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    print(f"Reindeer loan-intake demo on http://localhost:{port}", file=sys.stderr)
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
