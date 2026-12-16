import json
import re

from app import db, fixtures, mock_model

BANNED = re.compile(r"approv|declin|denied|guarantee|decision|pre-?qualif|interest rate|likely to fund", re.I)
KINDS = {0: "request", 3: "reminder_1", 7: "reminder_2"}


class GuardrailError(Exception):
    pass


def classify_document(ctx, document_id):
    doc = ctx.doc(document_id)
    path = db.ROOT / doc["path"]
    if mock_model._client_or_none() is not None and path.exists():
        t, conf, notes = mock_model.live_classify_doc(path)
        reader = "live_vision"
    else:
        t = fixtures.classify(doc["filename"])
        conf = 0.97 if t != "other" else 0.40
        notes = "irrelevant or duplicate attachment" if t == "other" else f"layout matches {t}"
        reader = "mock_fixture"
    ctx.conn.execute("UPDATE documents SET doc_type=?, type_confidence=?, status='classified' WHERE doc_id=?",
                     (t, conf, document_id))
    return {"doc_type": t, "confidence": conf, "notes": notes, "reader": reader}


def extract_fields(ctx, document_id, doc_type):
    doc = ctx.doc(document_id)
    schema = ctx.schemas.get(doc_type)
    if schema is None:
        raise GuardrailError(f"no extraction schema for {doc_type}")
    path = db.ROOT / doc["path"]
    if mock_model._client_or_none() is not None and path.exists():
        out = mock_model.live_extract_doc(path, doc_type, schema, document_id)
        reader = "live_vision"
    else:
        overrides = json.loads(doc["fixture"] or "{}")
        out = {}
        for i, name in enumerate(schema):
            v = overrides.get(name, fixtures.BASE[doc_type][name])
            val, conf = v if isinstance(v, list) else (v, round(0.99 - 0.01 * (i % 3), 2))
            out[name] = {"value": val, "confidence": conf, "source": {"document_id": document_id, "page": 1 + i // 3}}
        reader = "mock_fixture"
    if set(out) != set(schema):
        raise GuardrailError(f"extraction does not match {doc_type} schema")
    ctx.conn.execute("UPDATE documents SET status='extracted' WHERE doc_id=?", (document_id,))
    return {"doc_type": doc_type, "fields": out, "reader": reader}


def request_missing_docs(ctx, missing_items, explanation, marker=0):
    if sorted(missing_items) != sorted(ctx.missing):
        raise GuardrailError("chase must list exactly the missing items")
    f = ctx.file
    day0 = f["chase_day0"] if f["chase_day0"] is not None else db.today(ctx.conn)
    attempt = f["chase_attempt"] + 1
    lines = "\n".join(f"  - {fixtures.LABELS[m]}" for m in missing_items)
    prefix = "Final notice: " if marker == 7 else "Reminder: " if marker == 3 else ""
    business = ctx.value("business_name") or "there"
    body = (f"{prefix}Hello {business},\n\nTo keep your application {ctx.app_id} moving, please upload:\n{lines}\n\n"
            f"{explanation}\n\nPlease upload by Day {day0 + 10} through the portal.\n— Loan Operations")
    hit = BANNED.search(body)
    compliance = {"passed": not hit, "violation": hit.group(0) if hit else None}
    key = f"{ctx.app_id}|{','.join(sorted(missing_items))}|{attempt}"
    cur = ctx.conn.execute(
        "INSERT OR IGNORE INTO messages (app_id, idem_key, kind, body, compliance, sent, day) VALUES (?,?,?,?,?,?,?)",
        (ctx.app_id, key, KINDS[marker], body, json.dumps(compliance), int(not hit), db.today(ctx.conn)))
    ctx.conn.execute("UPDATE loan_files SET chase_attempt=? WHERE app_id=?", (attempt, ctx.app_id))
    ctx.reload()
    return {"message_id": cur.lastrowid, "idem_key": key, "kind": KINDS[marker],
            "sent": bool(cur.rowcount) and not hit, "compliance": compliance}


def escalate_to_human(ctx, reason_codes, summary, citations):
    rules = {r["rule"] for r in ctx.policy}
    for c in citations:
        if (c.get("rule") and c["rule"] not in rules) or (c.get("field") and c["field"] not in ctx.fields):
            raise GuardrailError(f"citation not in run context: {c}")
    ctx.conn.execute("UPDATE review_queue SET status='superseded' WHERE app_id=? AND status='open'", (ctx.app_id,))
    cur = ctx.conn.execute(
        "INSERT INTO review_queue (app_id, reason_codes, summary, citations, day) VALUES (?,?,?,?,?)",
        (ctx.app_id, json.dumps(reason_codes), summary, json.dumps(citations), db.today(ctx.conn)))
    return {"review_task_id": cur.lastrowid}


TOOLS = {f.__name__: f for f in (classify_document, extract_fields, request_missing_docs, escalate_to_human)}
