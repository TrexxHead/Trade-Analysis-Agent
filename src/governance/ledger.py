"""Point-in-time event ledger (K03) - additive tables in the existing trades.db.

* gov_lifecycle_events : append-only strategy-scope history (approvals, exceptions,
                         quarantines, revocations). UPDATE/DELETE are blocked by triggers.
* gov_signals          : one immutable row per distinct candidate plan (its levels, the
                         data it was built from, its versions). Only last_seen_at may change.
* gov_decisions        : append-only decision history per signal / market. A new row is
                         written only when the status or reasons change; it points at the
                         row it supersedes.
* gov_scan_stats       : aggregated no-signal / per-status counts per cycle (bounded).

Nothing here rewrites legacy tables. kora_plans only gains nullable columns.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS gov_lifecycle_events (
    event_id TEXT PRIMARY KEY,
    scope TEXT NOT NULL,                 -- '<setup key>|<instrument code>'
    version_id TEXT,
    kind TEXT NOT NULL,                  -- transition | exception | exception_revoked | migration
    from_state TEXT, to_state TEXT,
    actor TEXT NOT NULL,                 -- 'user' (a person, via the hub) or 'kora' (automatic, suppress-only)
    reason TEXT NOT NULL,
    evidence_json TEXT,
    policy_version TEXT NOT NULL, engine_version TEXT NOT NULL,
    created_at TEXT NOT NULL, expires_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_gov_life_scope ON gov_lifecycle_events(scope, created_at);
CREATE TRIGGER IF NOT EXISTS gov_life_no_update BEFORE UPDATE ON gov_lifecycle_events
BEGIN SELECT RAISE(ABORT, 'gov_lifecycle_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS gov_life_no_delete BEFORE DELETE ON gov_lifecycle_events
BEGIN SELECT RAISE(ABORT, 'gov_lifecycle_events is append-only'); END;

CREATE TABLE IF NOT EXISTS gov_signals (
    signal_id TEXT PRIMARY KEY,
    signal_key TEXT NOT NULL,
    scope TEXT NOT NULL, version_id TEXT,
    code TEXT NOT NULL, timeframe TEXT, direction TEXT NOT NULL, entry_type TEXT,
    entry REAL, stop REAL, tp1 REAL, tp2 REAL, planned_r REAL,
    first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, valid_until TEXT,
    data_asof TEXT, quote_asof TEXT, source TEXT, account_mode TEXT,
    policy_version TEXT NOT NULL, engine_version TEXT NOT NULL, feature_schema_version TEXT NOT NULL,
    context_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_gov_sig_key ON gov_signals(signal_key, last_seen_at);
CREATE INDEX IF NOT EXISTS idx_gov_sig_scope ON gov_signals(scope, first_seen_at);
CREATE TRIGGER IF NOT EXISTS gov_sig_immutable BEFORE UPDATE ON gov_signals
WHEN NEW.signal_id IS NOT OLD.signal_id OR NEW.entry IS NOT OLD.entry OR NEW.stop IS NOT OLD.stop
  OR NEW.tp1 IS NOT OLD.tp1 OR NEW.direction IS NOT OLD.direction OR NEW.first_seen_at IS NOT OLD.first_seen_at
  OR NEW.scope IS NOT OLD.scope OR NEW.context_json IS NOT OLD.context_json OR NEW.valid_until IS NOT OLD.valid_until
BEGIN SELECT RAISE(ABORT, 'gov_signals rows are immutable (only last_seen_at may change)'); END;
CREATE TRIGGER IF NOT EXISTS gov_sig_no_delete BEFORE DELETE ON gov_signals
BEGIN SELECT RAISE(ABORT, 'gov_signals is append-only'); END;

CREATE TABLE IF NOT EXISTS gov_decisions (
    decision_id TEXT PRIMARY KEY,
    signal_id TEXT REFERENCES gov_signals(signal_id),
    code TEXT NOT NULL, scope TEXT,
    status TEXT NOT NULL, reasons_json TEXT NOT NULL,
    evaluated_at TEXT NOT NULL, expires_at TEXT,
    account_mode TEXT, data_asof TEXT,
    policy_version TEXT NOT NULL, engine_version TEXT NOT NULL,
    supersedes_id TEXT, alerted INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_gov_dec_sig ON gov_decisions(signal_id, evaluated_at);
CREATE INDEX IF NOT EXISTS idx_gov_dec_code ON gov_decisions(code, evaluated_at);
CREATE INDEX IF NOT EXISTS idx_gov_dec_status ON gov_decisions(status, evaluated_at);
CREATE TRIGGER IF NOT EXISTS gov_dec_no_delete BEFORE DELETE ON gov_decisions
BEGIN SELECT RAISE(ABORT, 'gov_decisions is append-only'); END;
CREATE TRIGGER IF NOT EXISTS gov_dec_immutable BEFORE UPDATE ON gov_decisions
WHEN NEW.status IS NOT OLD.status OR NEW.reasons_json IS NOT OLD.reasons_json OR NEW.evaluated_at IS NOT OLD.evaluated_at
BEGIN SELECT RAISE(ABORT, 'gov_decisions rows are immutable (only the alerted flag may be set)'); END;

CREATE TABLE IF NOT EXISTS gov_scan_stats (
    cycle_id TEXT PRIMARY KEY, at TEXT NOT NULL, counts_json TEXT NOT NULL, seconds REAL
);

-- K03-b: every rule version ever seen, with the rules themselves (immutable apart from last_seen_at)
CREATE TABLE IF NOT EXISTS gov_strategy_versions (
    version_id TEXT PRIMARY KEY, setup TEXT NOT NULL, rules_json TEXT, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS gov_ver_immutable BEFORE UPDATE ON gov_strategy_versions
WHEN NEW.version_id IS NOT OLD.version_id OR NEW.rules_json IS NOT OLD.rules_json OR NEW.first_seen_at IS NOT OLD.first_seen_at
BEGIN SELECT RAISE(ABORT, 'gov_strategy_versions rows are immutable (only last_seen_at may change)'); END;
CREATE TRIGGER IF NOT EXISTS gov_ver_no_delete BEFORE DELETE ON gov_strategy_versions
BEGIN SELECT RAISE(ABORT, 'gov_strategy_versions is append-only'); END;

-- K03-c: instrument registry (refreshed from config/instruments.yaml; a reference table, not a ledger)
CREATE TABLE IF NOT EXISTS gov_instruments (
    code TEXT PRIMARY KEY, symbol TEXT, aliases_json TEXT, asset_class TEXT, session_tz TEXT, hours TEXT,
    feeds_json TEXT, digits INTEGER, updated_at TEXT NOT NULL
);

-- K03-e: incidents (backup failures, feed outages, scan gaps). Only resolved_at / resolution may change.
CREATE TABLE IF NOT EXISTS gov_incidents (
    incident_id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, key TEXT NOT NULL, severity TEXT NOT NULL,
    started_at TEXT NOT NULL, detected_at TEXT NOT NULL, resolved_at TEXT, detail TEXT, resolution TEXT
);
CREATE INDEX IF NOT EXISTS idx_gov_inc_open ON gov_incidents(kind, key, resolved_at);
CREATE TRIGGER IF NOT EXISTS gov_inc_immutable BEFORE UPDATE ON gov_incidents
WHEN NEW.kind IS NOT OLD.kind OR NEW.key IS NOT OLD.key OR NEW.started_at IS NOT OLD.started_at
  OR NEW.detected_at IS NOT OLD.detected_at OR NEW.detail IS NOT OLD.detail OR OLD.resolved_at IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'gov_incidents: only an open incident may be resolved'); END;
CREATE TRIGGER IF NOT EXISTS gov_inc_no_delete BEFORE DELETE ON gov_incidents
BEGIN SELECT RAISE(ABORT, 'gov_incidents is append-only'); END;

-- K06-e: spread observations from live quotes (append-only), the raw material for cost scenarios
CREATE TABLE IF NOT EXISTS gov_spread_obs (
    code TEXT NOT NULL, at TEXT NOT NULL, source TEXT NOT NULL, bid REAL, ask REAL, spread REAL NOT NULL,
    PRIMARY KEY (code, at, source)
) WITHOUT ROWID;
CREATE TRIGGER IF NOT EXISTS gov_spr_immutable BEFORE UPDATE ON gov_spread_obs
BEGIN SELECT RAISE(ABORT, 'gov_spread_obs is append-only'); END;

-- K03-d: your actual trades linked to the signal they followed (matched by market, side, time and price)
CREATE TABLE IF NOT EXISTS gov_trade_links (
    trade_id TEXT PRIMARY KEY, signal_id TEXT NOT NULL, account_kind TEXT, method TEXT NOT NULL, matched_at TEXT NOT NULL,
    entry_diff_r REAL, minutes_after REAL
);
CREATE TRIGGER IF NOT EXISTS gov_link_immutable BEFORE UPDATE ON gov_trade_links
BEGIN SELECT RAISE(ABORT, 'gov_trade_links is append-only'); END;
"""

PLAN_COLUMNS = {   # additive columns on the legacy kora_plans table (forward outcomes, engine-versioned)
    "signal_id": "TEXT", "engine_version": "TEXT", "known_at": "TEXT", "spread_at_signal": "REAL", "atr_at_signal": "REAL",
    "fill_time": "TEXT", "fill_price": "REAL", "exit_time": "TEXT", "exit_reason": "TEXT", "gross_r": "REAL",
    "net_r": "REAL", "cost_r": "REAL", "net_r_observed": "REAL", "net_r_severe": "REAL", "mfe_r": "REAL", "mae_r": "REAL",
    "ambiguous": "INTEGER", "cost_known": "INTEGER", "outcome_json": "TEXT",
}

DECISION_COLUMNS = {"dims_json": "TEXT"}        # S1.06: the persisted dimensions behind each decision
SIGNAL_COLUMNS = {"parent_id": "TEXT"}          # S2.08: stable parent across lower-timeframe re-detections

_READY: set = set()


def _db_key(conn) -> str:
    try:
        return conn.execute("PRAGMA database_list").fetchone()[2] or f"mem:{id(conn)}"
    except Exception:
        return f"mem:{id(conn)}"


def ensure(conn) -> None:
    k = _db_key(conn)
    if k in _READY and k and not k.startswith("mem:"):
        return
    conn.executescript(SCHEMA)
    from src.store.db import PLANS_SCHEMA
    conn.executescript(PLANS_SCHEMA)
    have = {r[1] for r in conn.execute("PRAGMA table_info(kora_plans)")}
    for col, typ in PLAN_COLUMNS.items():
        if col not in have:
            conn.execute(f"ALTER TABLE kora_plans ADD COLUMN {col} {typ}")
    have = {r[1] for r in conn.execute("PRAGMA table_info(gov_decisions)")}
    for col, typ in DECISION_COLUMNS.items():          # S1/S2: additive, older rows keep NULL
        if col not in have:
            conn.execute(f"ALTER TABLE gov_decisions ADD COLUMN {col} {typ}")
    have = {r[1] for r in conn.execute("PRAGMA table_info(gov_signals)")}
    for col, typ in SIGNAL_COLUMNS.items():
        if col not in have:
            conn.execute(f"ALTER TABLE gov_signals ADD COLUMN {col} {typ}")
    conn.commit()
    _READY.add(k)


def now_iso(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).isoformat()


def stable_hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:16]


# ------------------------------------------------------------------ lifecycle events
def add_event(conn, scope: str, kind: str, actor: str, reason: str, to_state: str | None = None,
              from_state: str | None = None, version_id: str | None = None, evidence: dict | None = None,
              expires_at: str | None = None, now: datetime | None = None) -> str:
    from src.governance.policy import versions
    ensure(conn)
    if actor not in ("user", "kora"):
        raise ValueError("actor must be 'user' or 'kora'")
    if not (reason or "").strip():
        raise ValueError("a reason is required")
    v = versions()
    eid = uuid.uuid4().hex
    conn.execute("INSERT INTO gov_lifecycle_events (event_id, scope, version_id, kind, from_state, to_state, actor, reason, "
                 "evidence_json, policy_version, engine_version, created_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (eid, scope, version_id, kind, from_state, to_state, actor, reason.strip()[:1000],
                  json.dumps(evidence, default=str) if evidence is not None else None,
                  v["policy_version"], v["engine_version"], now_iso(now), expires_at))
    conn.commit()
    return eid


def events(conn, scope: str | None = None, limit: int = 500) -> list[dict]:
    ensure(conn)
    q, p = "SELECT * FROM gov_lifecycle_events", []
    if scope:
        q, p = q + " WHERE scope = ?", [scope]
    rows = [dict(r) for r in conn.execute(q + " ORDER BY created_at DESC, rowid DESC LIMIT ?", (*p, limit))]
    for r in rows:
        r["evidence"] = json.loads(r["evidence_json"]) if r.get("evidence_json") else None
    return rows


# ------------------------------------------------------------------ signals
PARENT_STOP_ATR = 0.5          # S2.08: a re-detection whose stop moved less than this many ATR is the same idea
PARENT_WINDOW_S = 6 * 3600     # ... and only if the earlier signal was still being seen this recently


def find_parent(conn, scope: str | None, direction: str | None, stop, atr, t: datetime,
                window_s: float = PARENT_WINDOW_S) -> str | None:
    """S2.08: the stable parent of a new signal. A lower-timeframe re-detection of the same idea (same setup on the
    same market, same side, stop within 0.5 ATR, seen within the window) keeps the first signal's parent, so one
    market move is counted once in the evidence however many times the scanner re-finds it."""
    if not scope or not direction or stop is None or not atr:
        return None
    since = (t - timedelta(seconds=window_s)).isoformat()
    for r in conn.execute("SELECT signal_id, parent_id, stop FROM gov_signals WHERE scope = ? AND direction = ? "
                          "AND last_seen_at >= ? ORDER BY first_seen_at ASC", (scope, direction, since)):
        try:
            if abs(float(r["stop"]) - float(stop)) <= PARENT_STOP_ATR * float(atr):
                return r["parent_id"] or r["signal_id"]
        except (TypeError, ValueError):
            continue
    return None


def upsert_signal(conn, key: str, row: dict, validity_s: float, now: datetime | None = None, atr=None) -> dict:
    """Return the signal for this plan key. Re-detection of the same plan within its life reuses the row
    (so its validity clock keeps running from first sight); a plan that went away and came back much later
    is a new signal. A new signal that is a near-copy of a recent one (S2.08) records that one's parent_id."""
    ensure(conn)
    t = now or datetime.now(timezone.utc)
    prev = conn.execute("SELECT * FROM gov_signals WHERE signal_key = ? ORDER BY first_seen_at DESC LIMIT 1", (key,)).fetchone()
    if prev is not None:
        prev = dict(prev)
        gap = (t - datetime.fromisoformat(prev["last_seen_at"])).total_seconds()
        if gap <= max(2 * validity_s, 3600):
            conn.execute("UPDATE gov_signals SET last_seen_at = ? WHERE signal_id = ?", (t.isoformat(), prev["signal_id"]))
            conn.commit()
            prev["last_seen_at"] = t.isoformat()
            return prev
    from src.governance.policy import versions
    v = versions()
    sid = stable_hash([key, t.isoformat()])
    parent = find_parent(conn, row.get("scope"), row.get("direction"), row.get("stop"), atr, t) or sid
    rec = {"signal_id": sid, "signal_key": key, "first_seen_at": t.isoformat(), "last_seen_at": t.isoformat(),
           "valid_until": (t + timedelta(seconds=validity_s)).isoformat(), **v, **row, "parent_id": parent}
    cols = ["signal_id", "signal_key", "scope", "version_id", "code", "timeframe", "direction", "entry_type", "entry", "stop",
            "tp1", "tp2", "planned_r", "first_seen_at", "last_seen_at", "valid_until", "data_asof", "quote_asof", "source",
            "account_mode", "policy_version", "engine_version", "feature_schema_version", "context_json", "parent_id"]
    conn.execute(f"INSERT INTO gov_signals ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                 [rec.get(c) for c in cols])
    conn.commit()
    return rec


def get_signal(conn, signal_id: str) -> dict | None:
    ensure(conn)
    r = conn.execute("SELECT * FROM gov_signals WHERE signal_id = ?", (signal_id,)).fetchone()
    return dict(r) if r else None


# ------------------------------------------------------------------ decisions
def latest_decision(conn, signal_id: str | None, code: str) -> dict | None:
    ensure(conn)
    if signal_id:
        r = conn.execute("SELECT * FROM gov_decisions WHERE signal_id = ? ORDER BY evaluated_at DESC, rowid DESC LIMIT 1",
                         (signal_id,)).fetchone()
    else:
        r = conn.execute("SELECT * FROM gov_decisions WHERE signal_id IS NULL AND code = ? "
                         "ORDER BY evaluated_at DESC, rowid DESC LIMIT 1", (code,)).fetchone()
    return dict(r) if r else None


def record_decision(conn, d: dict) -> dict:
    """Append a decision unless it repeats the latest one for the same signal (status + reason codes)."""
    ensure(conn)
    prev = latest_decision(conn, d.get("signal_id"), d["code"])
    codes = sorted(r["code"] for r in d["reasons"])
    if prev and prev["status"] == d["status"] and sorted(r["code"] for r in json.loads(prev["reasons_json"])) == codes:
        d["decision_id"], d["supersedes_id"], d["recorded"] = prev["decision_id"], prev["supersedes_id"], False
        d["alerted"] = bool(prev["alerted"])
        return d
    d["decision_id"] = uuid.uuid4().hex
    d["supersedes_id"] = prev["decision_id"] if prev else None
    if not d.get("dimensions"):
        from src.governance.decision import dimensions
        d["dimensions"] = dimensions(d["reasons"])
    conn.execute("INSERT INTO gov_decisions (decision_id, signal_id, code, scope, status, reasons_json, evaluated_at, expires_at, "
                 "account_mode, data_asof, policy_version, engine_version, supersedes_id, dims_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (d["decision_id"], d.get("signal_id"), d["code"], d.get("scope"), d["status"], json.dumps(d["reasons"]),
                  d["evaluated_at"], d.get("expires_at"), d.get("account_mode"), d.get("data_asof"),
                  d["policy_version"], d["engine_version"], d["supersedes_id"], json.dumps(d["dimensions"])))
    conn.commit()
    d["recorded"], d["alerted"] = True, False
    return d


def mark_alerted(conn, decision_id: str) -> None:
    ensure(conn)
    conn.execute("UPDATE gov_decisions SET alerted = 1 WHERE decision_id = ?", (decision_id,))
    conn.commit()


def was_alerted(conn, signal_id: str) -> bool:
    ensure(conn)
    return bool(conn.execute("SELECT 1 FROM gov_decisions WHERE signal_id = ? AND alerted = 1 LIMIT 1", (signal_id,)).fetchone())


def decisions(conn, code: str | None = None, status: str | None = None, limit: int = 200) -> list[dict]:
    ensure(conn)
    q, p, w = "SELECT * FROM gov_decisions", [], []
    if code:
        w.append("code = ?"), p.append(code)
    if status:
        w.append("status = ?"), p.append(status)
    if w:
        q += " WHERE " + " AND ".join(w)
    rows = [dict(r) for r in conn.execute(q + " ORDER BY evaluated_at DESC, rowid DESC LIMIT ?", (*p, limit))]
    for r in rows:
        r["reasons"] = json.loads(r.pop("reasons_json"))
        dj = r.pop("dims_json", None)
        if dj:
            r["dimensions"] = json.loads(dj)
        else:                                   # rows written before S1: derive, labelled as derived
            from src.governance.decision import dimensions
            r["dimensions"], r["dimensions_derived"] = dimensions(r["reasons"]), True
    return rows


def record_scan(conn, cycle_id: str, counts: dict, seconds: float | None = None, keep: int = 5000) -> None:
    ensure(conn)
    conn.execute("INSERT OR REPLACE INTO gov_scan_stats (cycle_id, at, counts_json, seconds) VALUES (?,?,?,?)",
                 (cycle_id, now_iso(), json.dumps(counts), seconds))
    conn.execute("DELETE FROM gov_scan_stats WHERE cycle_id NOT IN (SELECT cycle_id FROM gov_scan_stats ORDER BY at DESC LIMIT ?)",
                 (keep,))
    conn.commit()
