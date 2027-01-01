"""Sanitized, disposable environments for traces and tests (brief S0: "use a sanitized fixture when runtime
access is absent").

Everything here is synthetic: a fake account (no real number), a made-up equity, synthetic candles and a
synthetic forward record written ONLY into a throwaway database. It refuses to touch Kora's real data files,
so a fixture can never leak into the evidence that counts.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

NOW = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)      # a Wednesday, gold open
SCOPE = "trend_pullback|XAUUSD"
META = {"code": "XAUUSD", "name": "Gold", "kind": "Metals", "currencies": ["USD"], "digits": 2}


def _guard(path: Path) -> None:
    from src.store.db import DEFAULT_DB_PATH
    real = {Path(DEFAULT_DB_PATH).resolve(), (Path(DEFAULT_DB_PATH).parent / "candles.db").resolve()}
    if Path(path).resolve() in real:
        raise RuntimeError("sandbox fixtures never write into Kora's real databases")


def seed_outcomes(conn, setup="trend_pullback", code="XAUUSD", rs=None, start=None, tag="fx") -> None:
    """Synthetic forward outcomes (fixture only) so a scope can pass qualification in a sandbox."""
    from src.sim.engine import ENGINE_VERSION
    rs = rs if rs is not None else [1.8, 1.8, -1.05] * 14
    t0 = start or NOW - timedelta(days=60)
    for i, r in enumerate(rs):
        t = (t0 + timedelta(hours=i)).isoformat()
        conn.execute("INSERT INTO kora_plans (dedupe_key, code, setup, direction, entry_type, entry, stop, tp1, created_at, status, "
                     "result_r, engine_version, net_r, net_r_severe, cost_known, exit_time) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (f"{tag}{setup}{code}{i}", code, setup, "long", "market", 100, 99, 102, t, "won" if r > 0 else "lost", r,
                      ENGINE_VERSION, r, r - 0.1, 1, t))
    conn.commit()


def env_db(path, t: datetime = NOW, approve: bool = True, scope: str = SCOPE):
    """A clean, fully-passing environment: fresh quote, live account seen 30 s ago, calibration 2 days old,
    calendar 1 h old, and (optionally) the scope qualified + approved by 'you' on synthetic evidence."""
    from src.governance import ledger as L
    from src.governance import lifecycle as LC
    from src.store.db import get_connection, kv_set, upsert_quotes
    _guard(Path(path))
    conn = get_connection(Path(path))
    L.ensure(conn)
    setup, code = scope.split("|", 1)
    seed_outcomes(conn, setup, code)
    if approve:
        rep = LC.qualify(conn, scope, t)
        if not rep["qualifies"]:
            raise RuntimeError(f"fixture did not qualify: {rep['failed']}")
        LC.approve(conn, scope, "fixture approval (sandbox only)", now=t)
    upsert_quotes(conn, {"XAUUSD": {"bid": 2650.0, "ask": 2650.4, "price": 2650.2}})
    conn.execute("UPDATE quotes SET updated_at = ?", ((t - timedelta(seconds=20)).isoformat(),))
    kv_set(conn, "account", {"login": 1, "type": "REAL", "equity": 1000})
    kv_set(conn, "account_seen", {"at": (t - timedelta(seconds=30)).isoformat()})
    kv_set(conn, "trained_at", (t - timedelta(days=2)).isoformat())
    kv_set(conn, "calendar", [])
    conn.execute("UPDATE kv SET updated_at = ? WHERE key = 'calendar'", ((t - timedelta(hours=1)).isoformat(),))
    conn.commit()
    return conn


def candidate(**over) -> dict:
    c = {"setup": "trend_pullback", "setup_name": "Trend pullback", "direction": "long", "entry_type": "market",
         "entry": 2650.0, "stop": 2640.0, "tp1": 2670.0, "tp2": 2680.0, "rr1": 2.0, "confidence": 72, "score": 72,
         "grade": "A", "sizing": {"tradable": True}, "timeframe": "H1"}
    c.update(over)
    return c


def report(cand: dict | None = None) -> dict:
    cand = cand or candidate()
    return {"code": "XAUUSD", "kind": "Metals", "exec_tf": "H1", "atr": 8.0, "digits": 2, "price": 2650.2,
            "candidates": [cand]}


def last_bar(t: datetime = NOW) -> dict:
    t = t.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    return {"H1": [{"time": t.isoformat(), "open": 2650, "high": 2651, "low": 2649, "close": 2650.2}]}


def trend_bars(n: int, tf_min: int, end: datetime, start_px: float = 2500.0, step: float = 0.6, seed: int = 3) -> list[dict]:
    """Deterministic synthetic up-trend with pullbacks, finished bars ending before `end`."""
    import math
    import random
    rnd = random.Random(seed)
    out, px = [], start_px
    t0 = end - timedelta(minutes=tf_min * n)
    for i in range(n):
        drift = step * (1 + 0.8 * math.sin(i / 7.0))
        o = px
        c = px + drift + rnd.uniform(-1.2, 1.0)
        hi, lo = max(o, c) + rnd.uniform(0.1, 1.5), min(o, c) - rnd.uniform(0.1, 1.5)
        out.append({"time": (t0 + timedelta(minutes=tf_min * i)).isoformat(), "open": round(o, 2), "high": round(hi, 2),
                    "low": round(lo, 2), "close": round(c, 2), "volume": 100 + i % 17})
        px = c
    return out
