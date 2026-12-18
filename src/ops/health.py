"""Service health and the optional external heartbeat (K04).

health(conn) is what /healthz, the hub banner and the heartbeat all read: last scan age, quote ages,
data source, account freshness, backup age/verification, governance versions and an overall state
(ok / degraded / down). 'degraded' means decisions fail closed until it clears.

Heartbeat: if KORA_HEARTBEAT_URL is set (e.g. a free healthchecks.io check you create yourself), Kora
pings it after each scan - the URL on success, URL + '/fail' when degraded. The monitor then alerts you
from OUTSIDE this PC when the pings stop (PC asleep, crashed, offline). Only the ping is sent: no data.
"""
from __future__ import annotations

import os
import urllib.request
from datetime import datetime, timezone


def _age(iso: str | None, now: datetime) -> float | None:
    if not iso:
        return None
    try:
        return (now - datetime.fromisoformat(iso)).total_seconds()
    except (TypeError, ValueError):
        return None


def health(conn, now: datetime | None = None) -> dict:
    from src.analyst.config import get_settings
    from src.governance.policy import versions
    from src.ops import backup
    from src.store.db import get_quotes, kv_get
    t = now or datetime.now(timezone.utc)
    s = get_settings(conn)
    interval = int(s.get("interval_minutes", 15)) * 60
    lc = kv_get(conn, "last_cycle") or {}
    scan_age = _age(lc.get("at"), t)
    q_ages = sorted(a for a in (_age(q.get("updated_at"), t) for q in get_quotes(conn).values()) if a is not None)
    feed = kv_get(conn, "heartbeat") or {}
    acct_age = _age((kv_get(conn, "account_seen") or {}).get("at"), t)
    try:
        bk = backup.status()
    except Exception as e:
        bk = {"error": str(e)}
    problems = []
    if scan_age is None or scan_age > 3 * interval:
        problems.append("scan loop stale" if scan_age else "no scan yet")
    if not q_ages or q_ages[0] > 900:
        problems.append("no fresh quotes")
    if os.environ.get("KORA_DATA_SOURCE") == "sim":
        problems.append("simulated data")
    bstate = kv_get(conn, "backup_state") or {}
    key_prob = backup.key_problem()
    if key_prob:
        problems.append("backup key invalid - backups are stopped (run scripts/backup_kora.py --check-key)")
    elif bstate.get("error"):
        problems.append("last backup failed: " + bstate["error"][:120])
    if bk.get("age_h") is None or bk["age_h"] > 26:
        problems.append("no recent backup")
    fs = kv_get(conn, "feed_state") or {}
    if fs.get("fallback"):
        problems.append("MT5 is down: prices come from the Deriv fallback feed (setups are watch-only)")
    try:
        from src.governance import registry as RG
        open_inc = RG.incidents(conn, open_only=True, limit=20)
    except Exception:
        open_inc = []
    try:    # K05-j: only reported when you've switched a mirror on; a stuck mirror never blocks decisions
        from src.feedback import outbox as FO
        fb = FO.health(conn, t)       # reported, but never degrades health or trips the heartbeat
    except Exception:
        fb = None
    state = "down" if scan_age is None or (scan_age or 0) > 6 * interval else ("degraded" if problems else "ok")
    return {"state": state, "problems": problems, "at": t.isoformat(), **versions(),
            "scan": {"last_at": lc.get("at"), "age_s": scan_age, "seconds": lc.get("seconds"), "errors": len(lc.get("errors") or [])},
            "quotes": {"n": len(q_ages), "freshest_s": q_ages[0] if q_ages else None,
                       "median_s": q_ages[len(q_ages) // 2] if q_ages else None},
            "source": feed.get("source"), "feed": {"source": fs.get("source") or feed.get("source"),
                                                   "fallback": bool(fs.get("fallback")), "since": fs.get("since")},
            "incidents_open": [{k: i.get(k) for k in ("kind", "key", "started_at", "detail")} for i in open_inc],
            "feedback_sync": fb,
            "account_age_s": acct_age,
            "backup": {**bk, "error": bstate.get("error"), "key_problem": bool(key_prob)}}


def ping(h: dict, url: str | None = None, timeout: float = 5.0) -> bool:
    url = url or os.environ.get("KORA_HEARTBEAT_URL")
    if not url:
        return False
    target = url if h.get("state") == "ok" else url.rstrip("/") + "/fail"
    try:
        req = urllib.request.Request(target, headers={"User-Agent": "kora-heartbeat"})
        with urllib.request.urlopen(req, timeout=timeout) as r:     # noqa: S310 - user-configured https URL
            return 200 <= r.status < 300
    except Exception:
        return False
