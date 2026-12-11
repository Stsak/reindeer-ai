import base64
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

from app import db, fixtures, harness

conn = db.connect()
UI = db.ROOT / "ui" / "index.html"


def j(v):
    return json.loads(v) if isinstance(v, str) and v[:1] in "[{" else v


def state(_):
    files = db.rows(conn, "SELECT app_id, scenario, state, missing, chase_day0, created_day FROM loan_files ORDER BY app_id DESC")
    return {"day": db.today(conn), "scenarios": {k: v["label"] for k, v in fixtures.SCENARIOS.items()},
            "labels": fixtures.LABELS, "config": harness.CONFIG,
            "files": [{**f, "missing": j(f["missing"])} for f in files],
            "queue": db.rows(conn, "SELECT * FROM work_queue ORDER BY id DESC LIMIT 40"),
            "review": [{**r, "reason_codes": j(r["reason_codes"]), "citations": j(r["citations"])}
                       for r in db.rows(conn, "SELECT * FROM review_queue ORDER BY id DESC")]}


def file(q):
    a = q["app_id"][0]
    f = db.rows(conn, "SELECT * FROM loan_files WHERE app_id=?", a)[0]
    runs = db.rows(conn, "SELECT run_id, attrs, start_ns FROM spans WHERE app_id=? AND name='orchestrator.run' "
                         "ORDER BY start_ns", a)
    return {"file": {**f, "fields": j(f["fields"]), "missing": j(f["missing"])},
            "documents": db.rows(conn, "SELECT * FROM documents WHERE app_id=? ORDER BY doc_id", a),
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


def upload(b):
    files = [(f["name"], base64.b64decode(f["data"]), {}) for f in b["files"]]
    return {"app_id": harness.ingest(conn, files, b.get("app_id") or None)}


GET = {"/api/state": state, "/api/file": file, "/api/run": run, "/api/dashboard": dashboard}
POST = {
    "/api/upload": upload,
    "/api/preset": lambda b: {"app_id": harness.load_scenario(conn, b["scenario"])},
    "/api/customer_docs": lambda b: {"app_id": harness.customer_sends(conn, b["app_id"], b["doc_types"])},
    "/api/analyst": lambda b: harness.analyst(conn, b["app_id"], b["action"]),
    "/api/advance": lambda b: harness.advance(conn, b.get("days")),
    "/api/reset": lambda b: globals().update(conn=db.reset()),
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
