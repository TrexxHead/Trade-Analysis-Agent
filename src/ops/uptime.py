"""Uptime and incident baseline (K14-a): the data for deciding "keep Kora on the PC, or pay for a VPS?".

Built only from what Kora has recorded: scan gaps (PC asleep, Kora stopped or crashed - noticed on restart), MT5 feed
fallbacks, and backup failures, over a window that starts no earlier than Kora's first recorded decision. Nothing is
estimated for time before records exist. With under MIN_DAYS of records the verdict says "not enough data yet".
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

MIN_DAYS = 14
WINDOW_DAYS = 28


def _dt(s: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(s) if s else None
    except ValueError:
        return None


def _overlap(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> float:
    return max(0.0, (min(a1, b1) - max(a0, b0)).total_seconds())


def baseline(conn, now: datetime | None = None, window_days: int = WINDOW_DAYS) -> dict:
    from src.governance import ledger as L
    L.ensure(conn)
    t1 = now or datetime.now(timezone.utc)
    first = conn.execute("SELECT MIN(evaluated_at) FROM gov_decisions").fetchone()[0]
    first_inc = conn.execute("SELECT MIN(started_at) FROM gov_incidents").fetchone()[0]
    starts = [d for d in (_dt(first), _dt(first_inc)) if d]
    if not starts:
        return {"days": 0, "enough": False, "verdict": "No records yet: start the Kora service and let it run."}
    t0 = max(min(starts), t1 - timedelta(days=window_days))
    span = (t1 - t0).total_seconds()
    rows = [dict(r) for r in conn.execute("SELECT kind, started_at, resolved_at FROM gov_incidents WHERE COALESCE(resolved_at, ?) >= ?",
                                          (t1.isoformat(), t0.isoformat()))]
    down = {"scan_gap": 0.0, "feed_fallback": 0.0}
    backups_failed = 0
    days: dict = {}
    for r in rows:
        a, b = _dt(r["started_at"]), _dt(r["resolved_at"]) or t1
        if not a:
            continue
        if r["kind"] in down:
            down[r["kind"]] += _overlap(a, b, t0, t1)
        if r["kind"] == "scan_gap":       # per-day split of the time Kora wasn't scanning
            d = max(a, t0)
            while d < min(b, t1):
                day_end = datetime.combine(d.date() + timedelta(days=1), datetime.min.time(), tzinfo=timezone.utc)
                seg = (min(b, t1, day_end) - d).total_seconds()
                days[d.date().isoformat()] = days.get(d.date().isoformat(), 0) + seg / 60
                d = day_end
        elif r["kind"].startswith("backup"):
            backups_failed += 1
    n_days = span / 86400
    scan_up = 1 - down["scan_gap"] / span if span > 0 else None
    mt5_up = 1 - down["feed_fallback"] / span if span > 0 else None
    weekly_gap_h = down["scan_gap"] / 3600 / max(n_days / 7, 1e-9)
    enough = n_days >= MIN_DAYS
    if not enough:
        verdict = (f"{n_days:.1f} days of records so far; the decision needs {MIN_DAYS}. Keep Kora running as usual and "
                   f"check back.")
    elif scan_up is not None and scan_up >= 0.97:
        verdict = (f"Kora was scanning {scan_up:.1%} of the time over {n_days:.0f} days. The PC is doing the job: a VPS "
                   f"would add about {weekly_gap_h:.1f} h of coverage a week.")
    else:
        verdict = (f"Kora was scanning {scan_up:.1%} of the time over {n_days:.0f} days: about {weekly_gap_h:.1f} h a week "
                   f"without scans. A Windows VPS (roughly $10-20/month) would close most of that gap. Your call.")
    return {"since": t0.isoformat(), "days": round(n_days, 1), "enough": enough,
            "scan_uptime": None if scan_up is None else round(scan_up, 4),
            "mt5_uptime": None if mt5_up is None else round(mt5_up, 4),
            "scan_gap_hours": round(down["scan_gap"] / 3600, 1), "fallback_hours": round(down["feed_fallback"] / 3600, 1),
            "gap_hours_per_week": round(weekly_gap_h, 1), "backup_failures": backups_failed,
            "by_day": [{"day": k, "minutes": round(v)} for k, v in sorted(days.items())][-14:], "verdict": verdict}
