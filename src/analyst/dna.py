"""Market DNA: how a market actually behaves, measured from its own finished candles.

Descriptive statistics, not signals. Every figure says how many days or bars it rests on, and the one question
that looks like an edge (does any hour drift one way?) is corrected for testing all 168 hours of the week.

From H1 bars, in New York time. A "day" is the FX trading day, 17:00 to 17:00 New York, so the Asia session
(evening in New York) belongs to the day it opens rather than being split in two:
- activity heatmap: average bar range by weekday x hour
- sessions: average Asia / London / New York range and its share of the day
- timing: which hour of the day the daily high and low usually form
- range used by now: how much of a normal day's range is usually done by this hour
From D1 bars:
- daily range percentiles and where today's range sits
- trend days vs range days, weekday profile, what follows up/down streaks
Pure Python, causal (the forming bar is dropped), read-only.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from statistics import NormalDist, mean
from zoneinfo import ZoneInfo

NY = "America/New_York"
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
SESSIONS = (("Asia", "Asia/Tokyo", 9, 18), ("London", "Europe/London", 8, 17), ("New York", "America/New_York", 8, 17))
MIN_DAYS = 20
HOURS_TESTED = 168
ROLL_HOUR = 17          # New York close: the FX day rolls here


def trading_day(lt: datetime):
    """The trading day a New York local time belongs to (17:00 rolls to the next day)."""
    return (lt + timedelta(hours=24 - ROLL_HOUR)).date()


def _t_crit(p_two_sided: float, df: int) -> float:
    """Student-t critical value (Cornish-Fisher from the normal), good to ~0.01 for df >= 10."""
    z = NormalDist().inv_cdf(1 - p_two_sided / 2)
    return z + (z ** 3 + z) / (4 * df) + (5 * z ** 5 + 16 * z ** 3 + 3 * z) / (96 * df ** 2)


def _t(x) -> datetime:
    t = x if isinstance(x, datetime) else datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _finished(candles: list[dict], tf_s: int, now: datetime) -> list[dict]:
    return [c for c in candles if _t(c["time"]) + timedelta(seconds=tf_s) <= now]


def _pct(v: list[float], q: float) -> float | None:
    if not v:
        return None
    s = sorted(v)
    k = (len(s) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _rank(v: list[float], x: float) -> int | None:
    """Percentile rank of x in v (0-100)."""
    if not v:
        return None
    return round(100 * sum(1 for y in v if y <= x) / len(v))


def _wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    if n == 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(100 * (c - h)), round(100 * (c + h))


def _by_day(h1: list[dict], tz) -> dict:
    days: dict = {}
    for c in h1:
        lt = _t(c["time"]).astimezone(tz)
        days.setdefault(trading_day(lt), []).append((lt, c))
    return days


def hourly(h1: list[dict], now: datetime) -> dict:
    tz = ZoneInfo(NY)
    h1 = _finished(h1, 3600, now)
    cells = [[[] for _ in range(24)] for _ in range(7)]
    rets = [[[] for _ in range(24)] for _ in range(7)]
    for c in h1:
        if not c.get("open"):
            continue
        lt = _t(c["time"]).astimezone(tz)
        cells[lt.weekday()][lt.hour].append((c["high"] - c["low"]) / c["open"] * 100)
        rets[lt.weekday()][lt.hour].append((c["close"] - c["open"]) / c["open"] * 100)
    heat = [[round(mean(x), 4) if len(x) >= 4 else None for x in row] for row in cells]
    counts = [[len(x) for x in row] for row in cells]
    # does any hour drift one way? t-test per cell, then Bonferroni for the 168 cells tested
    alpha = 0.05 / HOURS_TESTED
    crit = NormalDist().inv_cdf(1 - alpha / 2)          # shown as the large-sample bar; each cell uses its own df
    drift = []
    for d in range(7):
        for h in range(24):
            r = rets[d][h]
            if len(r) >= 20:
                m = mean(r)
                sd = math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)) or 1e-12
                t = m / (sd / math.sqrt(len(r)))
                if abs(t) >= _t_crit(alpha, len(r) - 1):
                    drift.append({"day": DAYS[d], "hour": h, "mean_pct": round(m, 4), "t": round(t, 2), "n": len(r)})

    days = _by_day(h1, tz)
    hi_hour, lo_hour, used = [0] * 24, [0] * 24, [[] for _ in range(24)]
    sess_rng = {s[0]: [] for s in SESSIONS}
    sess_share = {s[0]: [] for s in SESSIONS}
    full_days, day_ranges = 0, []
    for day, bars in days.items():
        if len(bars) < 20:                            # a short day (holiday, partial data) would skew timing
            continue
        full_days += 1
        dh, dl = max(c["high"] for _, c in bars), min(c["low"] for _, c in bars)
        rng = dh - dl
        if rng <= 0:
            continue
        day_ranges.append(rng / bars[0][1]["open"] * 100)
        hi_hour[next(lt.hour for lt, c in bars if c["high"] == dh)] += 1
        lo_hour[next(lt.hour for lt, c in bars if c["low"] == dl)] += 1
        run_h, run_l = -math.inf, math.inf
        for lt, c in bars:
            run_h, run_l = max(run_h, c["high"]), min(run_l, c["low"])
            used[lt.hour].append((run_h - run_l) / rng * 100)
        for name, stz, a, b in SESSIONS:
            z = ZoneInfo(stz)
            sb = [c for lt, c in bars if a <= _t(c["time"]).astimezone(z).hour < b]
            if len(sb) >= (b - a) - 1:
                sh, sl = max(c["high"] for c in sb), min(c["low"] for c in sb)
                sess_rng[name].append((sh - sl) / sb[0]["open"] * 100)
                sess_share[name].append((sh - sl) / rng * 100)
    sessions = [{"name": n, "avg_range_pct": round(mean(sess_rng[n]), 3) if sess_rng[n] else None,
                 "share_of_day": round(mean(sess_share[n])) if sess_share[n] else None, "days": len(sess_rng[n])}
                for n, *_ in SESSIONS]
    tot = sum(hi_hour) or 1
    return {
        "tz": NY, "bars": len(h1), "days": full_days,
        "from": h1[0]["time"] if h1 else None, "to": h1[-1]["time"] if h1 else None,
        "heat": heat, "counts": counts, "drift": drift, "drift_crit_t": round(crit, 2),
        "high_hour": [round(100 * x / tot, 1) for x in hi_hour], "low_hour": [round(100 * x / (sum(lo_hour) or 1), 1) for x in lo_hour],
        "used_by_hour": [round(mean(u)) if len(u) >= 5 else None for u in used],
        "sessions": sessions, "day_ranges": day_ranges, "roll_hour": ROLL_HOUR,
    }


def daily(d1: list[dict], now: datetime, today_range: float | None = None, price: float | None = None,
          day_ranges: list[float] | None = None) -> dict:
    d1 = [c for c in _finished(d1, 86400, now) if c.get("open")]
    rng = [(c["high"] - c["low"]) / c["open"] * 100 for c in d1]
    body = [abs(c["close"] - c["open"]) / (c["high"] - c["low"]) for c in d1 if c["high"] > c["low"]]
    trend = sum(1 for b in body if b >= 0.6)
    indec = sum(1 for b in body if b <= 0.3)
    wk = {d: [] for d in DAYS}
    wk_up = {d: [0, 0] for d in DAYS}
    for c in d1:
        d = DAYS[_t(c["time"]).weekday()]
        wk[d].append((c["high"] - c["low"]) / c["open"] * 100)
        wk_up[d][1] += 1
        wk_up[d][0] += c["close"] > c["open"]
    weekdays = [{"day": d, "avg_range_pct": round(mean(wk[d]), 3), "up_pct": round(100 * wk_up[d][0] / wk_up[d][1]), "n": wk_up[d][1]}
                for d in DAYS if len(wk[d]) >= 5]
    # what follows a run of N up (or down) days
    streaks = []
    dirs = [1 if c["close"] > c["open"] else -1 if c["close"] < c["open"] else 0 for c in d1]
    for side, word in ((1, "up"), (-1, "down")):
        for n in (2, 3, 4):
            k = tot = 0
            for i in range(n, len(dirs)):
                if all(dirs[i - j - 1] == side for j in range(n)):
                    tot += 1
                    k += dirs[i] == side
            if tot >= 10:
                streaks.append({"after": f"{n} {word} days", "same_pct": round(100 * k / tot), "n": tot, "ci": _wilson(k, tot)})
    out = {"days": len(d1), "from": d1[0]["time"] if d1 else None, "to": d1[-1]["time"] if d1 else None,
           "range_p": {q: round(_pct(rng, q / 100), 3) for q in (10, 25, 50, 75, 90)} if rng else None,
           "trend_day_pct": round(100 * trend / len(body)) if body else None,
           "range_day_pct": round(100 * indec / len(body)) if body else None,
           "weekdays": weekdays, "streaks": streaks}
    ref = day_ranges if day_ranges and len(day_ranges) >= MIN_DAYS else None    # same 17:00-17:00 day as "today"
    if today_range is not None and price and ref:
        tr = today_range / price * 100
        out["today"] = {"range_pct": round(tr, 3), "rank": _rank(ref, tr), "median_pct": round(_pct(ref, 0.5), 3), "days": len(ref)}
    return out


def build(code: str, h1: list[dict], d1: list[dict], now: datetime | None = None, quote: float | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    hd = hourly(h1, now)
    today_range = None
    if h1:
        tz = ZoneInfo(NY)
        today = trading_day(now.astimezone(tz))
        bars = [c for c in h1 if trading_day(_t(c["time"]).astimezone(tz)) == today]   # the forming bar counts: it's real so far
        if bars:
            today_range = max(c["high"] for c in bars) - min(c["low"] for c in bars)
    dd = daily(d1, now, today_range, quote or (h1[-1]["close"] if h1 else None), hd.pop("day_ranges"))
    enough = hd["days"] >= MIN_DAYS and dd["days"] >= MIN_DAYS
    hour_now = now.astimezone(ZoneInfo(NY)).hour
    used_now = hd["used_by_hour"][hour_now] if hd["used_by_hour"] else None
    notes = []
    if not enough:
        notes.append(f"Only {hd['days']} full days of hourly data and {dd['days']} daily bars: too little to describe this market yet.")
    notes.append("Descriptive only: this is how the market has behaved, not a forecast or an edge.")
    if hd["drift"]:
        notes.append(f"{len(hd['drift'])} hour(s) drifted one way beyond what testing 168 hours allows (|t| ≥ {hd['drift_crit_t']}). "
                     "Treat as a lead to research, not a rule.")
    else:
        notes.append("No hour of the week drifts up or down reliably once all 168 hours are tested together.")
    return {"code": code, "enough": enough, "hourly": hd, "daily": dd, "hour_now": hour_now, "used_now": used_now,
            "notes": notes, "computed_at": now.isoformat()}
