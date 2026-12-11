import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DOCS = DATA / "documents"
DB_PATH = DATA / "reindeer.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS loan_files (
  app_id TEXT PRIMARY KEY, scenario TEXT, state TEXT NOT NULL,
  fields TEXT NOT NULL DEFAULT '{}', missing TEXT NOT NULL DEFAULT '[]',
  chase_day0 INTEGER, chase_attempt INTEGER NOT NULL DEFAULT 0, created_day INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS transitions (
  id INTEGER PRIMARY KEY, app_id TEXT, from_state TEXT, to_state TEXT,
  reason TEXT, run_id TEXT, day INTEGER, ts TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS documents (
  doc_id TEXT PRIMARY KEY, app_id TEXT, filename TEXT, path TEXT, sha256 TEXT,
  doc_type TEXT, type_confidence REAL, fixture TEXT, status TEXT NOT NULL DEFAULT 'new', received_day INTEGER
);
CREATE TABLE IF NOT EXISTS work_queue (
  id INTEGER PRIMARY KEY, app_id TEXT, event_type TEXT, payload TEXT DEFAULT '{}',
  status TEXT NOT NULL, due_day INTEGER, run_id TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS review_queue (
  id INTEGER PRIMARY KEY, app_id TEXT, reason_codes TEXT, summary TEXT, citations TEXT,
  status TEXT NOT NULL DEFAULT 'open', analyst_action TEXT, day INTEGER
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY, app_id TEXT, idem_key TEXT UNIQUE, kind TEXT, body TEXT,
  compliance TEXT, sent INTEGER, day INTEGER
);
CREATE TABLE IF NOT EXISTS los_records (
  app_id TEXT, version INTEGER, state TEXT, fields TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (app_id, version)
);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY, app_id TEXT, run_id TEXT, action TEXT, reason TEXT, refs TEXT,
  day INTEGER, ts TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS spans (
  span_id TEXT PRIMARY KEY, trace_id TEXT, parent_id TEXT, name TEXT, app_id TEXT, run_id TEXT,
  start_ns INTEGER, end_ns INTEGER, status TEXT, attrs TEXT
);
CREATE TABLE IF NOT EXISTS clock (id INTEGER PRIMARY KEY CHECK (id = 1), day INTEGER NOT NULL);
INSERT OR IGNORE INTO clock VALUES (1, 0);
"""

APPEND_ONLY = ("audit_log", "spans", "transitions")


def connect():
    DOCS.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    for t in APPEND_ONLY:
        for op in ("UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t} "
                f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END"
            )
    return conn


def reset():
    if DB_PATH.exists():
        DB_PATH.unlink()
    for p in sorted(DOCS.rglob("*"), reverse=True):
        p.rmdir() if p.is_dir() else p.unlink()
    return connect()


def rows(conn, sql, *args):
    return [dict(r) for r in conn.execute(sql, args)]


def today(conn):
    return conn.execute("SELECT day FROM clock").fetchone()[0]


def audit(conn, app_id, run_id, action, reason, refs=None):
    conn.execute(
        "INSERT INTO audit_log (app_id, run_id, action, reason, refs, day) VALUES (?,?,?,?,?,?)",
        (app_id, run_id, action, reason, json.dumps(refs or []), today(conn)),
    )
