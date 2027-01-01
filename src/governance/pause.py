"""Persistent alert pause, global or per scope (brief S1.09-S1.11).

A pause holds NEW eligible-setup alerts. It is checked immediately before every delivery (and so before every
retry, which is just a later delivery attempt). Everything else keeps running: data collection, decisions and the
ledger, shadow reviews, offline feedback and, above all, warnings about positions you already hold.

Kinds:
  manual     you (hub or Telegram /pause); you can lift it from either
  emergency  hub only; lifting it needs an explicit reason in the hub, and every blocker is re-checked before any
             later alert (deliveries re-run the decision at send time)
The history is append-only (who, when, why, scope, how it ended). State survives restarts because it is derived
from that history, never kept in memory.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS gov_pause_events (
    event_id TEXT PRIMARY KEY, at TEXT NOT NULL, action TEXT NOT NULL, scope TEXT NOT NULL, kind TEXT NOT NULL,
    actor TEXT NOT NULL, cause TEXT NOT NULL, until TEXT
);
CREATE INDEX IF NOT EXISTS idx_gov_pause_scope ON gov_pause_events(scope, at);
CREATE TRIGGER IF NOT EXISTS gov_pause_ro BEFORE UPDATE ON gov_pause_events BEGIN SELECT RAISE(ABORT, 'gov_pause_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS gov_pause_nd BEFORE DELETE ON gov_pause_events BEGIN SELECT RAISE(ABORT, 'gov_pause_events is append-only'); END;
"""
GLOBAL = "*"
KINDS = ("manual", "emergency")
ACTORS = ("user", "telegram", "kora")


class PauseError(ValueError):
    pass


def ensure(conn) -> None:
    conn.executescript(SCHEMA)


def _now(now=None) -> datetime:
    return now or datetime.now(timezone.utc)


def _add(conn, action, scope, kind, actor, cause, until=None, now=None) -> str:
    ensure(conn)
    eid = uuid.uuid4().hex
    conn.execute("INSERT INTO gov_pause_events (event_id, at, action, scope, kind, actor, cause, until) VALUES (?,?,?,?,?,?,?,?)",
                 (eid, _now(now).isoformat(), action, scope, kind, actor, cause.strip()[:500], until))
    conn.commit()
    return eid


def pause(conn, scope: str = GLOBAL, cause: str = "", actor: str = "user", kind: str = "manual", until: str | None = None,
          now=None) -> str:
    """Pause new eligible alerts for a scope: '*' (everything), 'code:XAUUSD', or a strategy scope 'setup|XAUUSD'."""
    if kind not in KINDS:
        raise PauseError(f"kind must be one of {KINDS}")
    if actor not in ACTORS:
        raise PauseError(f"actor must be one of {ACTORS}")
    if kind == "emergency" and actor != "user":
        raise PauseError("an emergency pause is set in the hub")
    if not cause.strip():
        raise PauseError("say why you're pausing")
    return _add(conn, "pause", scope or GLOBAL, kind, actor, cause, until, now)


def current(conn, scope: str, now=None) -> dict | None:
    """The active pause on exactly this scope, or None."""
    ensure(conn)
    r = conn.execute("SELECT * FROM gov_pause_events WHERE scope = ? ORDER BY at DESC, rowid DESC LIMIT 1", (scope,)).fetchone()
    if not r or r["action"] != "pause":
        return None
    if r["until"]:
        try:
            if datetime.fromisoformat(r["until"]) <= _now(now):
                return None
        except ValueError:
            pass
    return dict(r)


def resume(conn, scope: str = GLOBAL, reason: str = "", actor: str = "user", now=None) -> str:
    cur = current(conn, scope, now)
    if not cur:
        raise PauseError("nothing is paused there")
    if cur["kind"] == "emergency":
        if actor != "user":
            raise PauseError("an emergency pause can only be lifted in the hub")
        if len(reason.strip()) < 10:
            raise PauseError("lifting an emergency pause needs a reason (10+ characters)")
    if not reason.strip():
        raise PauseError("say why you're resuming")
    return _add(conn, "resume", scope, cur["kind"], actor, reason, None, now)


def active(conn, now=None) -> list[dict]:
    ensure(conn)
    scopes = [r[0] for r in conn.execute("SELECT DISTINCT scope FROM gov_pause_events")]
    return [p for p in (current(conn, s, now) for s in scopes) if p]


def blocking(conn, scope: str | None = None, code: str | None = None, now=None) -> list[dict]:
    """Active pauses that hold an alert for this strategy scope / market."""
    want = {GLOBAL} | ({scope} if scope else set()) | ({f"code:{code}"} if code else set())
    return [p for p in active(conn, now) if p["scope"] in want]


def history(conn, limit: int = 50) -> list[dict]:
    ensure(conn)
    return [dict(r) for r in conn.execute("SELECT * FROM gov_pause_events ORDER BY at DESC, rowid DESC LIMIT ?", (limit,))]


def describe(p: dict) -> str:
    where = "all new setup alerts" if p["scope"] == GLOBAL else (
        p["scope"][5:] + " alerts" if p["scope"].startswith("code:") else p["scope"].replace("|", " on ") + " alerts")
    return f"{'Emergency pause' if p['kind'] == 'emergency' else 'Paused'}: {where} since {p['at'][:16].replace('T', ' ')} UTC ({p['cause']})"
