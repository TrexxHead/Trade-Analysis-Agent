"""The agent ledger: every model call, every assessment, every review and every note, append-only.

Nothing here can be edited or deleted after it is written (SQLite triggers). That is what makes the scorecard
honest: Atlas's view is on record before the outcome is known, and can't be tidied afterwards.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_runs (
    run_id TEXT PRIMARY KEY, at TEXT NOT NULL, job TEXT NOT NULL, agent TEXT NOT NULL, provider TEXT, model TEXT,
    status TEXT NOT NULL, error_kind TEXT, error TEXT, input_tokens INTEGER, output_tokens INTEGER, cached_tokens INTEGER,
    cost_usd REAL, prompt_hash TEXT
);
CREATE TRIGGER IF NOT EXISTS agent_runs_ro BEFORE UPDATE ON agent_runs BEGIN SELECT RAISE(ABORT, 'agent_runs is append-only'); END;
CREATE TRIGGER IF NOT EXISTS agent_runs_nd BEFORE DELETE ON agent_runs BEGIN SELECT RAISE(ABORT, 'agent_runs is append-only'); END;
CREATE TABLE IF NOT EXISTS agent_assessments (
    assessment_id TEXT PRIMARY KEY, at TEXT NOT NULL, run_id TEXT, job TEXT NOT NULL, agent TEXT NOT NULL, phase TEXT NOT NULL,
    code TEXT, signal_id TEXT, decision_id TEXT, verdict TEXT, direction TEXT, payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS agent_assess_sig ON agent_assessments (signal_id);
CREATE TRIGGER IF NOT EXISTS agent_assess_ro BEFORE UPDATE ON agent_assessments BEGIN SELECT RAISE(ABORT, 'agent_assessments is append-only'); END;
CREATE TRIGGER IF NOT EXISTS agent_assess_nd BEFORE DELETE ON agent_assessments BEGIN SELECT RAISE(ABORT, 'agent_assessments is append-only'); END;
CREATE TABLE IF NOT EXISTS agent_reviews (
    review_id TEXT PRIMARY KEY, at TEXT NOT NULL, code TEXT NOT NULL, signal_id TEXT UNIQUE, decision_id TEXT,
    decision_status TEXT, setup TEXT, direction TEXT, mode TEXT NOT NULL, atlas_available INTEGER NOT NULL,
    kora_id TEXT, atlas_blind_id TEXT, atlas_review_id TEXT, agreement_json TEXT, consolidated_json TEXT,
    would_veto INTEGER NOT NULL DEFAULT 0
);
CREATE TRIGGER IF NOT EXISTS agent_reviews_ro BEFORE UPDATE ON agent_reviews BEGIN SELECT RAISE(ABORT, 'agent_reviews is append-only'); END;
CREATE TRIGGER IF NOT EXISTS agent_reviews_nd BEFORE DELETE ON agent_reviews BEGIN SELECT RAISE(ABORT, 'agent_reviews is append-only'); END;
CREATE TABLE IF NOT EXISTS agent_notes (
    note_id TEXT PRIMARY KEY, at TEXT NOT NULL, job TEXT NOT NULL, subject TEXT, period TEXT, run_id TEXT,
    payload_json TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS agent_notes_ro BEFORE UPDATE ON agent_notes BEGIN SELECT RAISE(ABORT, 'agent_notes is append-only'); END;
CREATE TRIGGER IF NOT EXISTS agent_notes_nd BEFORE DELETE ON agent_notes BEGIN SELECT RAISE(ABORT, 'agent_notes is append-only'); END;
-- S1.03: the immutable, redacted snapshot both agents assessed (same id on Kora's and Atlas's rows)
CREATE TABLE IF NOT EXISTS agent_snapshots (
    snapshot_id TEXT PRIMARY KEY, at TEXT NOT NULL, code TEXT, signal_id TEXT, redaction_version TEXT NOT NULL,
    packet TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS agent_snap_ro BEFORE UPDATE ON agent_snapshots BEGIN SELECT RAISE(ABORT, 'agent_snapshots is append-only'); END;
CREATE TRIGGER IF NOT EXISTS agent_snap_nd BEFORE DELETE ON agent_snapshots BEGIN SELECT RAISE(ABORT, 'agent_snapshots is append-only'); END;
"""
# additive columns (S1.03 / S1.05 / S6): older rows keep NULL and stay readable
ASSESS_COLUMNS = {"snapshot_id": "TEXT", "prompt_version": "TEXT", "model": "TEXT", "evidence_json": "TEXT",
                  "missing_json": "TEXT", "expires_at": "TEXT", "latency_ms": "INTEGER"}
REVIEW_COLUMNS = {"snapshot_id": "TEXT", "independent": "INTEGER", "conflict": "TEXT", "routing_json": "TEXT",
                  "expires_at": "TEXT", "review_state": "TEXT", "selection": "TEXT", "selection_p": "REAL",
                  "kora_logged_at": "TEXT", "atlas_done_at": "TEXT", "latency_ms": "INTEGER"}
_READY: set = set()


def ensure(conn) -> None:
    try:
        k = conn.execute("PRAGMA database_list").fetchone()[2] or f"mem:{id(conn)}"
    except Exception:
        k = f"mem:{id(conn)}"
    if k in _READY and not k.startswith("mem:"):
        return
    conn.executescript(SCHEMA)
    for table, cols in (("agent_assessments", ASSESS_COLUMNS), ("agent_reviews", REVIEW_COLUMNS)):
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for col, typ in cols.items():
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    conn.commit()
    _READY.add(k)


def _now(now=None) -> str:
    return (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")


def _id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def record_run(conn, job: str, agent: str, status: str, *, provider=None, model=None, error_kind=None, error=None,
               usage=None, cost_usd=None, prompt_hash=None, now=None) -> str:
    ensure(conn)
    rid = _id("run")
    u = usage or {}
    conn.execute("INSERT INTO agent_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (rid, _now(now), job, agent, provider, model, status, error_kind, (error or "")[:300] or None,
                  u.get("input"), u.get("output"), u.get("cached"), cost_usd, prompt_hash))
    conn.commit()
    return rid


def record_assessment(conn, job: str, agent: str, phase: str, payload: dict, *, run_id=None, code=None, signal_id=None,
                      decision_id=None, now=None, snapshot_id=None, prompt_version=None, model=None, evidence=None,
                      missing=None, expires_at=None, latency_ms=None) -> str:
    ensure(conn)
    aid = _id("as")
    conn.execute("INSERT INTO agent_assessments (assessment_id, at, run_id, job, agent, phase, code, signal_id, decision_id, "
                 "verdict, direction, payload_json, snapshot_id, prompt_version, model, evidence_json, missing_json, expires_at, "
                 "latency_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (aid, _now(now), run_id, job, agent, phase, code, signal_id, decision_id, payload.get("verdict"),
                  payload.get("direction"), json.dumps(payload, default=str), snapshot_id, prompt_version, model,
                  json.dumps(evidence) if evidence is not None else None, json.dumps(missing) if missing is not None else None,
                  expires_at, latency_ms))
    conn.commit()
    return aid


def record_snapshot(conn, packet: str, *, code=None, signal_id=None, redaction_version: str = "r1", now=None) -> str:
    """Store the exact text both agents assessed, once; the id is its content hash (the same packet -> the same id)."""
    import hashlib
    ensure(conn)
    sid = "snap-" + hashlib.sha256(packet.encode()).hexdigest()[:16]
    conn.execute("INSERT OR IGNORE INTO agent_snapshots (snapshot_id, at, code, signal_id, redaction_version, packet) "
                 "VALUES (?, ?, ?, ?, ?, ?)", (sid, _now(now), code, signal_id, redaction_version, packet))
    conn.commit()
    return sid


def snapshot(conn, snapshot_id: str | None) -> dict | None:
    if not snapshot_id:
        return None
    ensure(conn)
    r = conn.execute("SELECT * FROM agent_snapshots WHERE snapshot_id = ?", (snapshot_id,)).fetchone()
    return dict(r) if r else None


def record_review(conn, row: dict, now=None) -> str | None:
    """One review per signal. Returns the id, or None if this signal was already reviewed."""
    ensure(conn)
    rid = _id("rv")
    ind = row.get("independent")
    cur = conn.execute(
        "INSERT OR IGNORE INTO agent_reviews (review_id, at, code, signal_id, decision_id, decision_status, setup, direction, mode, "
        "atlas_available, kora_id, atlas_blind_id, atlas_review_id, agreement_json, consolidated_json, would_veto, snapshot_id, "
        "independent, conflict, routing_json, expires_at, review_state, selection, selection_p, kora_logged_at, atlas_done_at, "
        "latency_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (rid, _now(now), row["code"], row.get("signal_id"), row.get("decision_id"), row.get("decision_status"), row.get("setup"),
         row.get("direction"), row["mode"], int(bool(row.get("atlas_available"))), row.get("kora_id"), row.get("atlas_blind_id"),
         row.get("atlas_review_id"), json.dumps(row.get("agreement") or {}), json.dumps(row.get("consolidated") or {}),
         int(bool(row.get("would_veto"))), row.get("snapshot_id"), None if ind is None else int(bool(ind)),
         row.get("conflict"), json.dumps(row["conflict_detail"]) if row.get("conflict_detail") is not None else None,
         row.get("expires_at"), row.get("review_state"), row.get("selection"), row.get("selection_p"),
         row.get("kora_logged_at"), row.get("atlas_done_at"), row.get("latency_ms")))
    conn.commit()
    return rid if cur.rowcount else None


def record_note(conn, job: str, payload: dict, *, subject=None, period=None, run_id=None, now=None) -> str:
    ensure(conn)
    nid = _id("note")
    conn.execute("INSERT INTO agent_notes VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (nid, _now(now), job, subject, period, run_id, json.dumps(payload, default=str)))
    conn.commit()
    return nid


def _row(r) -> dict:
    d = dict(r)
    for k in ("payload_json", "agreement_json", "consolidated_json", "routing_json", "evidence_json", "missing_json"):
        if k in d:
            try:
                d[k[:-5]] = json.loads(d.pop(k) or "null")
            except ValueError:
                d[k[:-5]] = None
    return d


def review_for(conn, signal_id: str | None) -> dict | None:
    if not signal_id:
        return None
    ensure(conn)
    r = conn.execute("SELECT * FROM agent_reviews WHERE signal_id = ?", (signal_id,)).fetchone()
    return full_review(conn, _row(r)) if r else None


def assessment(conn, aid: str | None) -> dict | None:
    if not aid:
        return None
    r = conn.execute("SELECT * FROM agent_assessments WHERE assessment_id = ?", (aid,)).fetchone()
    return _row(r) if r else None


def full_review(conn, rv: dict) -> dict:
    rv["kora"] = (assessment(conn, rv.get("kora_id")) or {}).get("payload")
    rv["atlas_blind"] = (assessment(conn, rv.get("atlas_blind_id")) or {}).get("payload")
    rv["atlas"] = (assessment(conn, rv.get("atlas_review_id")) or {}).get("payload")
    return rv


def reviews(conn, limit: int = 50, since: str | None = None) -> list[dict]:
    ensure(conn)
    q, a = "SELECT * FROM agent_reviews", []
    if since:
        q, a = q + " WHERE at >= ?", [since]
    rows = conn.execute(q + " ORDER BY at DESC LIMIT ?", (*a, limit)).fetchall()
    return [full_review(conn, _row(r)) for r in rows]


def notes(conn, job: str | None = None, limit: int = 20) -> list[dict]:
    ensure(conn)
    q, a = "SELECT * FROM agent_notes", []
    if job:
        q, a = q + " WHERE job = ?", [job]
    return [_row(r) for r in conn.execute(q + " ORDER BY at DESC LIMIT ?", (*a, limit)).fetchall()]


def last_note(conn, job: str, period: str | None = None) -> dict | None:
    ensure(conn)
    q, a = "SELECT * FROM agent_notes WHERE job = ?", [job]
    if period:
        q, a = q + " AND period = ?", [job, period]
    r = conn.execute(q + " ORDER BY at DESC LIMIT 1", a).fetchone()
    return _row(r) if r else None


def runs(conn, limit: int = 30) -> list[dict]:
    ensure(conn)
    return [dict(r) for r in conn.execute("SELECT * FROM agent_runs ORDER BY at DESC LIMIT ?", (limit,)).fetchall()]
