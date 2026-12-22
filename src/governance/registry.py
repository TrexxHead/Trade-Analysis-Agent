"""Reference registries and operational records for the ledger (K03-b/c/d/e, K06-e).

* strategy versions: every rule version a signal was produced under, with the rules themselves
* instruments: aliases, asset class, session time zone and which feeds can serve each market
* incidents: backup failures, feed fallbacks and scan gaps, with when they started, were noticed and ended
* spread observations: bid/ask spreads sampled from live quotes
* trade links: your real trades matched to the signal they followed, and a read-only plan-vs-actual view

All of this is record-keeping. Nothing here changes a decision, and nothing places or touches a trade.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from src.governance import ledger as L

SPREAD_EVERY_S = 900          # one spread sample per market per 15 minutes
SPREAD_KEEP_DAYS = 180
LINK_HOURS = 12               # a trade must open within 12 h of the signal...
LINK_STOP_FRAC = 0.6          # ...at a price within 0.6 x the planned stop distance of the entry

SESSION_TZ = {"Forex": "America/New_York", "Metals": "America/New_York", "Indices": "America/New_York",
              "Crypto": "UTC", "Synthetics": "UTC"}
HOURS = {"Forex": "Sun 22:00 - Fri 21:00 UTC", "Metals": "Sun 23:00 - Fri 21:00 UTC, daily break ~21:00-22:00",
         "Indices": "exchange hours + futures session", "Crypto": "24/7", "Synthetics": "24/7 (Deriv-generated)"}


def _now(now=None) -> datetime:
    return now or datetime.now(timezone.utc)


# ------------------------------------------------------------------ strategy versions (K03-b)
def see_version(conn, version_id: str | None, setup: str, rules=None, now: datetime | None = None) -> None:
    if not version_id:
        return
    L.ensure(conn)
    t = _now(now).isoformat()
    cur = conn.execute("UPDATE gov_strategy_versions SET last_seen_at = ? WHERE version_id = ?", (t, version_id))
    if cur.rowcount == 0:
        conn.execute("INSERT OR IGNORE INTO gov_strategy_versions (version_id, setup, rules_json, first_seen_at, last_seen_at) "
                     "VALUES (?, ?, ?, ?, ?)", (version_id, setup, json.dumps(rules, default=str, sort_keys=True), t, t))
    conn.commit()


def versions(conn, setup: str | None = None, limit: int = 200) -> list[dict]:
    L.ensure(conn)
    q, a = "SELECT * FROM gov_strategy_versions", []
    if setup:
        q, a = q + " WHERE setup = ?", [setup]
    return [dict(r) for r in conn.execute(q + " ORDER BY first_seen_at DESC LIMIT ?", a + [limit])]


# ------------------------------------------------------------------ instruments (K03-c)
def sync_instruments(conn, metas: list[dict], now: datetime | None = None) -> int:
    """Refresh the instrument registry from config. Returns how many markets it holds."""
    L.ensure(conn)
    t = _now(now).isoformat()
    for m in metas:
        kind = m.get("kind") or ""
        aliases = sorted({a for a in [m.get("symbol"), m.get("deriv_symbol"), m.get("metaapi_symbol"), *(m.get("aliases") or [])]
                          if a and a != m["code"]})
        feeds = {"mt5": bool(m.get("symbol")), "deriv": bool(m.get("deriv_symbol") or kind == "Synthetics"),
                 "account_data": "mt5 only"}
        conn.execute("INSERT INTO gov_instruments (code, symbol, aliases_json, asset_class, session_tz, hours, feeds_json, digits, "
                     "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(code) DO UPDATE SET symbol = excluded.symbol, "
                     "aliases_json = excluded.aliases_json, asset_class = excluded.asset_class, session_tz = excluded.session_tz, "
                     "hours = excluded.hours, feeds_json = excluded.feeds_json, digits = excluded.digits, updated_at = excluded.updated_at",
                     (m["code"], m.get("symbol"), json.dumps(aliases), kind, SESSION_TZ.get(kind, "UTC"), HOURS.get(kind),
                      json.dumps(feeds), m.get("digits"), t))
    conn.commit()
    return conn.execute("SELECT COUNT(*) FROM gov_instruments").fetchone()[0]


def instruments(conn) -> list[dict]:
    L.ensure(conn)
    out = []
    for r in conn.execute("SELECT * FROM gov_instruments ORDER BY asset_class, code"):
        d = dict(r)
        d["aliases"], d["feeds"] = json.loads(d.pop("aliases_json") or "[]"), json.loads(d.pop("feeds_json") or "{}")
        out.append(d)
    return out


# ------------------------------------------------------------------ incidents (K03-e)
def open_incident(conn, kind: str, key: str, detail: str, severity: str = "warn", started_at: str | None = None,
                  now: datetime | None = None) -> int:
    """Open an incident, or return the one already open for (kind, key)."""
    L.ensure(conn)
    row = conn.execute("SELECT incident_id FROM gov_incidents WHERE kind = ? AND key = ? AND resolved_at IS NULL "
                       "ORDER BY incident_id DESC LIMIT 1", (kind, key)).fetchone()
    if row:
        return row[0]
    t = _now(now).isoformat()
    cur = conn.execute("INSERT INTO gov_incidents (kind, key, severity, started_at, detected_at, detail) VALUES (?, ?, ?, ?, ?, ?)",
                       (kind, key, severity, started_at or t, t, detail[:600]))
    conn.commit()
    return cur.lastrowid


def resolve_incident(conn, kind: str, key: str, resolution: str, now: datetime | None = None) -> int:
    L.ensure(conn)
    cur = conn.execute("UPDATE gov_incidents SET resolved_at = ?, resolution = ? WHERE kind = ? AND key = ? AND resolved_at IS NULL",
                       (_now(now).isoformat(), resolution[:400], kind, key))
    conn.commit()
    return cur.rowcount


def record_gap(conn, kind: str, key: str, started_at: str, ended_at: str, detail: str, severity: str = "warn",
               now: datetime | None = None) -> int:
    """A closed incident noticed after the fact (e.g. the PC was asleep): started, detected and resolved at once."""
    L.ensure(conn)
    t = _now(now).isoformat()
    cur = conn.execute("INSERT INTO gov_incidents (kind, key, severity, started_at, detected_at, detail) VALUES (?, ?, ?, ?, ?, ?)",
                       (kind, key, severity, started_at, t, detail[:600]))
    conn.execute("UPDATE gov_incidents SET resolved_at = ?, resolution = ? WHERE incident_id = ?",
                 (ended_at, "noticed on restart", cur.lastrowid))
    conn.commit()
    return cur.lastrowid


def incidents(conn, open_only: bool = False, limit: int = 100) -> list[dict]:
    L.ensure(conn)
    q = "SELECT * FROM gov_incidents" + (" WHERE resolved_at IS NULL" if open_only else "")
    out = []
    for r in conn.execute(q + " ORDER BY incident_id DESC LIMIT ?", (limit,)):
        d = dict(r)
        try:
            end = datetime.fromisoformat(d["resolved_at"]) if d["resolved_at"] else datetime.now(timezone.utc)
            d["minutes"] = round((end - datetime.fromisoformat(d["started_at"])).total_seconds() / 60)
        except (TypeError, ValueError):
            d["minutes"] = None
        out.append(d)
    return out


# ------------------------------------------------------------------ spread observations (K06-e)
_last_spread: dict = {}


def record_spreads(conn, quotes: dict, source: str | None, now: datetime | None = None) -> int:
    L.ensure(conn)
    t = _now(now)
    n = 0
    for code, q in (quotes or {}).items():
        bid, ask = q.get("bid"), q.get("ask")
        if not bid or not ask or ask <= bid:
            continue
        k = (code, source)
        if k in _last_spread and (t - _last_spread[k]).total_seconds() < SPREAD_EVERY_S:
            continue
        _last_spread[k] = t
        conn.execute("INSERT OR IGNORE INTO gov_spread_obs (code, at, source, bid, ask, spread) VALUES (?, ?, ?, ?, ?, ?)",
                     (code, t.isoformat(timespec="seconds"), source or "unknown", bid, ask, round(ask - bid, 10)))
        n += 1
    if n:
        conn.execute("DELETE FROM gov_spread_obs WHERE at < ?", ((t - timedelta(days=SPREAD_KEEP_DAYS)).isoformat(),))
        conn.commit()
    return n


def spread_summary(conn, code: str, days: int = 30) -> dict:
    L.ensure(conn)
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    xs = sorted(r[0] for r in conn.execute("SELECT spread FROM gov_spread_obs WHERE code = ? AND at >= ?", (code, since)))
    if not xs:
        return {"n": 0}
    q = lambda f: xs[min(len(xs) - 1, int(f * len(xs)))]   # noqa: E731
    return {"n": len(xs), "median": q(0.5), "p90": q(0.9), "p99": q(0.99), "max": xs[-1]}


# ------------------------------------------------------------------ trade <-> signal links (K03-d)
def link_trades(conn, trades: list[dict], symbol_to_code: dict, kind_of=None, now: datetime | None = None) -> int:
    """Match each of your trades to the reviewed signal it most plausibly followed: same market and side, opened
    within LINK_HOURS after the signal was first seen, at a price within LINK_STOP_FRAC x the planned stop distance.
    Only signals that reached you (ELIGIBLE or WATCH decisions) are candidates. Writes each link once."""
    L.ensure(conn)
    done = {r[0] for r in conn.execute("SELECT trade_id FROM gov_trade_links")}
    sigs = [dict(r) for r in conn.execute(
        "SELECT DISTINCT s.* FROM gov_signals s JOIN gov_decisions d ON d.signal_id = s.signal_id "
        "WHERE d.status IN ('ELIGIBLE_FOR_REVIEW', 'WATCH') ORDER BY s.first_seen_at")]
    if not sigs:
        return 0
    n = 0
    for t in trades:
        if t.get("id") in done or not t.get("open_time") or t.get("open_price") is None:
            continue
        code = symbol_to_code.get(t.get("symbol")) or t.get("symbol")
        side = "long" if str(t.get("direction", "")).lower() in ("buy", "long") else "short"
        try:
            ot = datetime.fromisoformat(str(t["open_time"]).replace("Z", "+00:00"))
            ot = ot if ot.tzinfo else ot.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        best = None
        for s in sigs:
            if s["code"] != code or s["direction"] != side or s["entry"] is None or s["stop"] is None:
                continue
            dt = (ot - datetime.fromisoformat(s["first_seen_at"])).total_seconds() / 60
            risk = abs(s["entry"] - s["stop"]) or 1e-12
            diff = (t["open_price"] - s["entry"]) / risk * (1 if side == "long" else -1)
            if 0 <= dt <= LINK_HOURS * 60 and abs(diff) <= LINK_STOP_FRAC:
                if best is None or dt < best[1]:
                    best = (s, dt, diff)
        if best:
            conn.execute("INSERT OR IGNORE INTO gov_trade_links (trade_id, signal_id, account_kind, method, matched_at, entry_diff_r, "
                         "minutes_after) VALUES (?, ?, ?, 'auto', ?, ?, ?)",
                         (t["id"], best[0]["signal_id"], kind_of(t.get("account_id")) if kind_of else None,
                          _now(now).isoformat(), round(best[2], 3), round(best[1], 1)))
            n += 1
    if n:
        conn.commit()
    return n


def plan_vs_actual(conn, limit: int = 50) -> list[dict]:
    """Read-only: what Kora planned next to what you actually did, for every linked trade."""
    L.ensure(conn)
    rows = conn.execute(
        "SELECT l.*, s.code, s.direction, s.entry, s.stop, s.tp1, s.first_seen_at, s.scope, "
        "t.open_time, t.open_price, t.close_time, t.close_price, t.pnl, t.volume, "
        "(SELECT p.net_r FROM kora_plans p WHERE p.signal_id = s.signal_id ORDER BY p.id DESC LIMIT 1) AS plan_net_r "
        "FROM gov_trade_links l JOIN gov_signals s ON s.signal_id = l.signal_id LEFT JOIN trades t ON t.id = l.trade_id "
        "ORDER BY t.open_time DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        risk = abs((d["entry"] or 0) - (d["stop"] or 0)) or None
        sign = 1 if d["direction"] == "long" else -1
        d["actual_r"] = (round(sign * (d["close_price"] - d["open_price"]) / risk, 2)
                         if risk and d.get("close_price") is not None and d.get("open_price") is not None else None)
        out.append(d)
    return out
