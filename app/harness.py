import hashlib
import json
import re
import time
import uuid

from app import db, fixtures, mock_model, policy
from app.tools import TOOLS, GuardrailError
from app.tracing import span

MAX_STEPS = 40
MARKERS = {3: "reminder", 7: "reminder", 10: "sla_expired"}
ALLOWED = {
    None: {"received"}, "received": {"classifying"},
    "classifying": {"extracting", "human_review"}, "extracting": {"policy_check", "human_review"},
    "policy_check": {"underwriting_ready", "customer_chase", "human_review"},
    "underwriting_ready": {"classifying"}, "customer_chase": {"classifying", "human_review"},
    "human_review": {"extracting", "customer_chase", "underwriting_ready", "withdrawn"}, "withdrawn": set(),
}


def _load_skills():
    root = db.ROOT / "skills"
    skills = {}
    for p in root.glob("*.md"):
        text = p.read_text()
        meta = dict(re.findall(r"^(\w+): (.+)$", text.split("---")[1], re.M))
        skills[p.stem] = {"tool": meta["tool"], "args": [a.strip() for a in meta["args"].split(",")], "prompt": text}
    schemas = {t: json.loads(b) for t, b in re.findall(r"### (\w+)\n```json\n(.*?)```", skills["extraction"]["prompt"], re.S)}
    return skills, schemas, json.loads((root / "config.json").read_text())


SKILLS, SCHEMAS, CONFIG = _load_skills()


class Ctx:
    def __init__(self, conn, app_id, run_id, event_type):
        self.conn, self.app_id, self.run_id, self.event_type = conn, app_id, run_id, event_type
        self.schemas, self.steps, self.called, self.policy, self.flags = SCHEMAS, 0, False, [], []
        self.reload()

    def reload(self):
        self.file = db.rows(self.conn, "SELECT * FROM loan_files WHERE app_id=?", self.app_id)[0]
        self.fields = json.loads(self.file["fields"])
        self.missing = json.loads(self.file["missing"])

    def docs(self):
        return db.rows(self.conn, "SELECT * FROM documents WHERE app_id=? ORDER BY doc_id", self.app_id)

    def doc(self, doc_id):
        return db.rows(self.conn, "SELECT * FROM documents WHERE doc_id=? AND app_id=?", doc_id, self.app_id)[0]

    def value(self, name):
        return policy.val(self.fields, name)

    def save_fields(self):
        self.conn.execute("UPDATE loan_files SET fields=?, missing=? WHERE app_id=?",
                          (json.dumps(self.fields), json.dumps(self.missing), self.app_id))

    def span(self, name, **attrs):
        return span(name, loan_file_id=self.app_id, run_id=self.run_id, **attrs)


ONESHOT = {"request_missing_docs", "escalate_to_human"}


def run_skill(ctx, name, config_key, **extra):
    skill = SKILLS[name]
    ctx.called = False
    with ctx.span("skill.load", skill=name, tool=skill["tool"], config_key=config_key, config_value=CONFIG[config_key]):
        while True:
            ctx.steps += 1
            if ctx.steps > MAX_STEPS:
                raise GuardrailError(f"max steps ({MAX_STEPS}) reached")
            with ctx.span("model.step", skill=name, step=ctx.steps) as set_step:
                t0 = time.time()
                s = mock_model.step(name, ctx, extra)
                model_ms = round((time.time() - t0) * 1000, 2)
                if set(s) != {"observation", "conclusion", "next_tool_call"}:
                    raise GuardrailError("model step failed schema validation")
                call = s["next_tool_call"]
                set_step(model=mock_model.MODEL, source=mock_model.LAST_SOURCE,
                         observation=s["observation"], conclusion=s["conclusion"],
                         next_tool_call=call or "close_out",
                         system_prompt=mock_model.LAST_TRACE.get("system_prompt"),
                         user_prompt=mock_model.LAST_TRACE.get("user_prompt"),
                         raw_response=mock_model.LAST_TRACE.get("raw_response"),
                         tokens=len(json.dumps(s)) // 4 + 600, latency_ms=model_ms)
                if call is None:
                    return
                if call["name"] != skill["tool"] or set(call["args"]) != set(skill["args"]):
                    raise GuardrailError(f"tool call rejected by allowlist/schema: {call['name']}")
                t1 = time.time()
                with ctx.span("tool.call", tool_name=call["name"], args=call["args"]) as set_:
                    try:
                        result = TOOLS[call["name"]](ctx, **call["args"], **extra.get("tool_extra", {}))
                    except GuardrailError as e:
                        set_(outcome="rejected", guardrail_result=str(e),
                             latency_ms=round((time.time() - t1) * 1000, 2))
                        raise
                    set_(outcome="ok", guardrail_result="passed", result=result,
                         latency_ms=round((time.time() - t1) * 1000, 2))
                if call["name"] == "extract_fields":
                    ctx.fields.update(result["fields"])
                    ctx.save_fields()
                ctx.called = True
                if call["name"] in ONESHOT:
                    return


def cross_check(ctx):
    rev, ttm = ctx.fields.get("annual_revenue"), ctx.fields.get("revenue_ttm")
    if rev and ttm and abs(rev["value"] - ttm["value"]) / rev["value"] > 0.02:
        rev["conflicts_with"] = [{"document_id": ttm["source"]["document_id"], "field": "revenue_ttm", "value": ttm["value"]}]
    ctx.save_fields()


def evaluate(ctx):
    doc_types = {d["doc_type"] for d in ctx.docs() if d["status"] == "extracted"}
    with ctx.span("policy.check") as set_:
        ctx.policy = policy.check_policy(ctx.fields, doc_types)
        ctx.flags = policy.flags(ctx.fields)
        ctx.missing = policy.missing_docs(ctx.fields, doc_types)
        ctx.save_fields()
        set_(results=ctx.policy, flags=ctx.flags, missing=ctx.missing)


def route(ctx):
    move(ctx, "policy_check", "Running deterministic policy checks")
    evaluate(ctx)
    required, reasons = policy.required_route(ctx.policy, ctx.flags)
    ctx.steps += 1
    with ctx.span("model.step", skill="routing", step=ctx.steps) as set_step:
        t0 = time.time()
        p = mock_model.propose(ctx)
        model_ms = round((time.time() - t0) * 1000, 2)
        set_step(model=mock_model.MODEL, source=mock_model.LAST_SOURCE,
                 observation=p["observation"], conclusion=p["conclusion"],
                 next_tool_call="close_out", proposed_state=p["proposed_state"],
                 system_prompt=mock_model.LAST_TRACE.get("system_prompt"),
                 user_prompt=mock_model.LAST_TRACE.get("user_prompt"),
                 raw_response=mock_model.LAST_TRACE.get("raw_response"),
                 tokens=len(json.dumps(p)) // 4 + 200, latency_ms=model_ms)
    verdict = "approved" if p["proposed_state"] == required else "overridden"
    with ctx.span("routing.guard", proposed_state=p["proposed_state"], required_state=required,
                  verdict=verdict, reasons=reasons):
        pass
    act(ctx, required, reasons, "route:" + required)


def act(ctx, state, reasons, config_key):
    if state == "customer_chase":
        run_skill(ctx, "chase_drafting", config_key)
    elif state == "human_review":
        run_skill(ctx, "review_summary", config_key, reasons=reasons)
    commit(ctx, state, ", ".join(reasons) or "all rules pass")


def move(ctx, to, reason):
    frm = ctx.file["state"]
    if to not in ALLOWED[frm]:
        raise GuardrailError(f"transition {frm} -> {to} not allowed")
    ctx.conn.execute("UPDATE loan_files SET state=? WHERE app_id=?", (to, ctx.app_id))
    ctx.conn.execute("INSERT INTO transitions (app_id, from_state, to_state, reason, run_id, day) VALUES (?,?,?,?,?,?)",
                     (ctx.app_id, frm, to, reason, ctx.run_id, db.today(ctx.conn)))
    ctx.reload()


def commit(ctx, to, reason):
    with ctx.span("state.commit", from_state=ctx.file["state"], to_state=to, reason=reason) as set_:
        move(ctx, to, reason)
        version = ctx.conn.execute("SELECT COUNT(*) FROM los_records WHERE app_id=?", (ctx.app_id,)).fetchone()[0] + 1
        ctx.conn.execute("INSERT INTO los_records (app_id, version, state, fields) VALUES (?,?,?,?)",
                         (ctx.app_id, version, to, json.dumps({k: f["value"] for k, f in ctx.fields.items()})))
        cancel_timers(ctx)
        if to == "customer_chase":
            day0 = ctx.file["chase_day0"]
            if day0 is None:
                day0 = db.today(ctx.conn)
                ctx.conn.execute("UPDATE loan_files SET chase_day0=? WHERE app_id=?", (day0, ctx.app_id))
            for m in MARKERS:
                if day0 + m > db.today(ctx.conn):
                    enqueue(ctx.conn, ctx.app_id, "timer_fired", {"marker": m}, status="scheduled", due_day=day0 + m)
        else:
            ctx.conn.execute("UPDATE loan_files SET chase_day0=NULL WHERE app_id=?", (ctx.app_id,))
        refs = [r["rule"] for r in ctx.policy if r["status"] in ("fail", "conflict")] + [f["field"] for f in ctx.flags]
        db.audit(ctx.conn, ctx.app_id, ctx.run_id, f"state -> {to}", reason, refs)
        set_(routing_guard_result="approved", los_version=version)


def cancel_timers(ctx):
    ctx.conn.execute("UPDATE work_queue SET status='canceled' WHERE app_id=? AND status='scheduled'", (ctx.app_id,))


def on_documents(ctx, payload):
    if ctx.file["state"] in ("human_review", "withdrawn"):
        db.audit(ctx.conn, ctx.app_id, ctx.run_id, "documents held", f"file is in {ctx.file['state']}; analyst decides")
        return
    cancel_timers(ctx)
    move(ctx, "classifying", "New documents received")
    run_skill(ctx, "classification", ctx.event_type)
    if any(d["status"] == "new" for d in ctx.docs()):
        raise GuardrailError("classification exited with unclassified documents")
    move(ctx, "extracting", "Documents classified")
    run_skill(ctx, "extraction", ctx.event_type)
    if any(d["status"] == "classified" and d["doc_type"] != "other" for d in ctx.docs()):
        raise GuardrailError("extraction exited with unextracted documents")
    cross_check(ctx)
    route(ctx)


def on_timer(ctx, payload):
    if ctx.file["state"] != "customer_chase":
        return
    m = payload["marker"]
    evaluate(ctx)
    if MARKERS[m] == "reminder":
        run_skill(ctx, "chase_drafting", "timer_fired:reminder", tool_extra={"marker": m})
        db.audit(ctx.conn, ctx.app_id, ctx.run_id, f"chase reminder (Day {m})", "no response", ctx.missing)
    else:
        act(ctx, "human_review", ["SLA_EXPIRED", "MISSING_DOCS"], "timer_fired:sla_expired")


def on_analyst(ctx, payload):
    a = payload["action"]
    ctx.conn.execute("UPDATE review_queue SET status='resolved', analyst_action=? WHERE app_id=? AND status='open'",
                     (a, ctx.app_id))
    db.audit(ctx.conn, ctx.app_id, ctx.run_id, f"analyst: {a}", payload.get("note", ""))
    if a == "correct_fields":
        for fl in policy.flags(ctx.fields):
            f = ctx.fields[fl["field"]]
            f.update(confidence=1.0, source={**f["source"], "verified_by": "analyst"})
            f.pop("conflicts_with", None)
        ctx.save_fields()
        move(ctx, "extracting", "Analyst confirmed flagged fields")
        run_skill(ctx, "extraction", "analyst_correct_fields")
        route(ctx)
    elif a == "request_docs":
        evaluate(ctx)
        if not ctx.missing:
            raise GuardrailError("no missing documents to request")
        run_skill(ctx, "chase_drafting", "analyst_request_docs")
        commit(ctx, "customer_chase", "Analyst requested documents")
    elif a == "clear":
        commit(ctx, "underwriting_ready", "Analyst cleared exception (credit-officer sign-off recorded)")
    elif a == "withdraw":
        commit(ctx, "withdrawn", "Analyst withdrew file")
    else:
        raise GuardrailError(f"unknown analyst action {a}")


HANDLERS = {"new_file": on_documents, "new_documents": on_documents, "timer_fired": on_timer, "analyst_action": on_analyst}


def run_event(conn, job):
    run_id = "R-" + uuid.uuid4().hex[:8]
    conn.execute("UPDATE work_queue SET status='running', run_id=? WHERE id=?", (run_id, job["id"]))
    ctx = Ctx(conn, job["app_id"], run_id, job["event_type"])
    payload = json.loads(job["payload"])
    with ctx.span("orchestrator.run", event_type=job["event_type"], payload=payload) as set_:
        try:
            HANDLERS[job["event_type"]](ctx, payload)
            outcome = "ok"
        except GuardrailError as e:
            outcome = f"guardrail: {e}"
            db.audit(conn, ctx.app_id, run_id, "guardrail stop", str(e))
            ctx.reload()
            if "human_review" in ALLOWED[ctx.file["state"]]:
                commit(ctx, "human_review", f"HARNESS_GUARDRAIL: {e}")
        set_(outcome=outcome, final_state=ctx.file["state"], steps=ctx.steps)
    conn.execute("UPDATE work_queue SET status='done' WHERE id=?", (job["id"],))


def process_queue(conn):
    while True:
        job = db.rows(conn, "SELECT * FROM work_queue WHERE status='queued' ORDER BY id LIMIT 1")
        if not job:
            return
        run_event(conn, job[0])


def enqueue(conn, app_id, event_type, payload=None, status="queued", due_day=None):
    conn.execute("INSERT INTO work_queue (app_id, event_type, payload, status, due_day) VALUES (?,?,?,?,?)",
                 (app_id, event_type, json.dumps(payload or {}), status, due_day))


def ingest(conn, files, app_id=None, scenario=None):
    """files: [(filename, bytes, overrides)]. Returns app_id."""
    day = db.today(conn)
    event = "new_documents"
    if not app_id:
        n = conn.execute("SELECT COUNT(*) FROM loan_files").fetchone()[0]
        app_id, event = f"LF-2026-{417 + n:05d}", "new_file"
        conn.execute("INSERT INTO loan_files (app_id, scenario, state, created_day) VALUES (?,?,?,?)",
                     (app_id, scenario or "upload", "received", day))
        conn.execute("INSERT INTO transitions (app_id, from_state, to_state, reason, day) VALUES (?,?,?,?,?)",
                     (app_id, None, "received", "Ingest: package received", day))
    folder = db.DOCS / app_id
    folder.mkdir(parents=True, exist_ok=True)
    for name, data, overrides in files:
        k = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] + 1
        doc_id = f"D-{k:04d}"
        path = folder / f"{doc_id}_{name}"
        path.write_bytes(data)
        conn.execute("INSERT INTO documents (doc_id, app_id, filename, path, sha256, fixture, received_day) "
                     "VALUES (?,?,?,?,?,?,?)", (doc_id, app_id, name, str(path.relative_to(db.ROOT)),
                                               hashlib.sha256(data).hexdigest(), json.dumps(overrides), day))
    enqueue(conn, app_id, event, {"documents": [f[0] for f in files]})
    process_queue(conn)
    return app_id


def load_scenario(conn, scenario):
    return ingest(conn, fixtures.package_bytes(scenario), scenario=scenario)


def customer_sends(conn, app_id, doc_types):
    biz = next((json.loads(r["fields"]).get("business_name", {}).get("value")
                for r in db.rows(conn, "SELECT fields FROM loan_files WHERE app_id=?", (app_id,))), None) or fixtures.BASE["application"]["business_name"]
    return ingest(conn, [(fixtures.FILENAMES[t], fixtures.make_doc_bytes(t, biz), {}) for t in doc_types], app_id)


def analyst(conn, app_id, action):
    enqueue(conn, app_id, "analyst_action", {"action": action})
    process_queue(conn)


def advance(conn, days=None):
    if days is None:
        nxt = conn.execute("SELECT MIN(due_day) FROM work_queue WHERE status='scheduled'").fetchone()[0]
        days = max(1, (nxt or db.today(conn) + 1) - db.today(conn))
    for _ in range(days):
        conn.execute("UPDATE clock SET day = day + 1")
        conn.execute("UPDATE work_queue SET status='queued' WHERE status='scheduled' AND due_day<=?", (db.today(conn),))
        process_queue(conn)
