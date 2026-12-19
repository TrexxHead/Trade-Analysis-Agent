"""Candle integrity (K06): finished bars only, and quality checks per symbol and timeframe.

`closed_bars` separates the bar that is still forming from the bars that have finished. Signals are only ever
evaluated on finished bars (a forming bar can paint a setup that is gone when it closes); the forming bar is
kept for the live price only.

`check` reports gaps, duplicates, out-of-order timestamps and impossible or outlier bars. Weekend and daily
maintenance breaks are expected for FX, metals and indices and are counted separately; synthetic indices and
crypto trade 24/7, so any gap there is unexpected.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

TF_MIN = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440, "W1": 10080}
ALWAYS_OPEN_KINDS = {"synthetics", "synthetic", "crypto"}   # trade 24/7: any gap is unexpected


def _t(s: str) -> datetime:
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def closed_bars(candles: list[dict], tf: str, now: datetime | None = None) -> tuple[list[dict], dict | None]:
    """(finished bars, forming bar or None). A bar is finished once its open time + the timeframe has passed."""
    if not candles:
        return [], None
    now = now or datetime.now(timezone.utc)
    step = timedelta(minutes=TF_MIN.get(tf, 60))
    try:
        if _t(candles[-1]["time"]) + step <= now:          # the usual live case: nothing forming
            return candles, None
        # S2: drop EVERY bar not finished at `now` (a replay handed future bars must not leak them); the bar forming at
        # `now` is returned separately, never as a finished value.
        fin, forming = [], None
        for b in candles:
            o = _t(b["time"])
            if o + step <= now:
                fin.append(b)
            elif o <= now and forming is None:
                forming = b
        return fin, forming
    except (KeyError, ValueError):
        return candles, None


def _expected_break(a: datetime, b: datetime, synthetic: bool) -> bool:
    """A gap that the market's own hours explain: the FX/metals weekend (Fri ~21:00 -> Sun ~22:00 UTC) and the
    daily roll-over pause. Synthetics never close, so nothing is expected for them."""
    if synthetic:
        return False
    if a.weekday() >= 4 and (b - a) <= timedelta(days=3, hours=2) and (a.weekday() == 4 and a.hour >= 19 or a.weekday() >= 5):
        return True
    return (b - a) <= timedelta(hours=2, minutes=5) and a.hour in (19, 20, 21, 22, 23)


def _closed_throughout(a: datetime, b: datetime, step: timedelta, hmap: dict | None) -> bool:
    """True when every missing bar between a and b falls in an hour this market is learned to be closed."""
    if not hmap or not hmap.get("slots"):
        return False
    slots, t, n = set(hmap["slots"]), a + step, 0
    while t < b and n < 5000:
        if t.weekday() * 24 + t.hour in slots:
            return False
        t, n = t + step, n + 1
    return True


def check(candles: list[dict], tf: str, kind: str = "", now: datetime | None = None, hours: dict | None = None) -> dict:
    """Quality report for one series. Never modifies the candles. `hours` is the market's learned trading-hours map
    (src/ingest/sessions.py): a gap that falls entirely in closed hours is a market closure, not a data fault."""
    step = timedelta(minutes=TF_MIN.get(tf, 60))
    synthetic = (kind or "").lower() in ALWAYS_OPEN_KINDS
    out = {"tf": tf, "bars": len(candles), "duplicates": 0, "out_of_order": 0, "gaps": 0, "expected_breaks": 0,
           "largest_gap_bars": 0, "bad_bars": 0, "outliers": 0, "first": None, "last": None, "stale_minutes": None,
           "issues": []}
    if not candles:
        out["issues"].append("no candles")
        return out
    out["first"], out["last"] = candles[0]["time"], candles[-1]["time"]
    seen, prev = set(), None
    ranges = []
    for k, c in enumerate(candles):
        try:
            t = _t(c["time"])
        except (KeyError, ValueError):
            out["bad_bars"] += 1
            continue
        if c["time"] in seen:
            out["duplicates"] += 1
        seen.add(c["time"])
        o, h, lo, cl = (c.get(x) for x in ("open", "high", "low", "close"))
        if None in (o, h, lo, cl) or h < lo or not (lo <= o <= h) or not (lo <= cl <= h):
            out["bad_bars"] += 1
        else:
            rng = h - lo
            if len(ranges) >= 50:
                med = sorted(ranges[-100:])[len(ranges[-100:]) // 2]
                if med > 0 and rng > 12 * med and not synthetic:
                    out["outliers"] += 1
            ranges.append(rng)
        if prev is not None:
            if t < prev:
                out["out_of_order"] += 1
            elif t - prev > step * 1.5:
                if (_closed_throughout(prev, t, step, hours) or (not (hours or {}).get("slots") and _expected_break(prev, t, synthetic))
                        or (tf in ("D1", "W1") and not synthetic)):
                    out["expected_breaks"] += 1
                else:
                    out["gaps"] += 1
                    out["largest_gap_bars"] = max(out["largest_gap_bars"], int((t - prev) / step) - 1)
        prev = t if prev is None or t > prev else prev
    now = now or datetime.now(timezone.utc)
    try:
        out["stale_minutes"] = max(0, int((now - _t(candles[-1]["time"])).total_seconds() // 60) - TF_MIN.get(tf, 60))
    except ValueError:
        pass
    for key, one, many, note in (("duplicates", "duplicate timestamp", "duplicate timestamps", ""),
                                 ("out_of_order", "timestamp out of order", "timestamps out of order", ""),
                                 ("bad_bars", "impossible bar", "impossible bars", " (high below low, or open/close outside the range)"),
                                 ("gaps", "unexpected gap", "unexpected gaps", ""),
                                 ("outliers", "outlier bar", "outlier bars", " (range over 12× the recent median)")):
        if out[key]:
            out["issues"].append(f"{out[key]} {one if out[key] == 1 else many}{note}")
    out["ok"] = not (out["duplicates"] or out["out_of_order"] or out["bad_bars"])
    out["grade"] = "bad" if not out["ok"] else ("watch" if out["gaps"] or out["outliers"] else "good")
    return out


# Review A31: abnormal bars are judged against each market's OWN past ranges (predeclared, past-only), so Boom/Crash
# spikes that are normal for those markets are not flagged while a rare spike or a feed fault is.
ABNORMAL_MIN_HISTORY = 200        # finished bars needed before the check can say anything
ABNORMAL_LOOKBACK = 500           # past bars the threshold is drawn from
ABNORMAL_QUANTILE = 0.995         # the last bar must exceed this quantile of past ranges ...
ABNORMAL_MEDIAN_MULT = 3.0        # ... and be at least this many times the past median range


def abnormal_bar(candles: list[dict], tf: str, now: datetime | None = None) -> dict | None:
    """The newest FINISHED bar, checked against the market's own earlier ranges only. Returns a finding or None."""
    fin, _ = closed_bars(candles or [], tf, now)
    if not fin:
        return None
    last = fin[-1]
    o, h, lo, cl = (last.get(x) for x in ("open", "high", "low", "close"))
    if None in (o, h, lo, cl) or h < lo or not (lo <= o <= h) or not (lo <= cl <= h):
        return {"kind": "impossible bar", "time": last.get("time"), "detail": "the last candle's prices don't fit together"}
    past = [c["high"] - c["low"] for c in fin[-(ABNORMAL_LOOKBACK + 1):-1]
            if c.get("high") is not None and c.get("low") is not None and c["high"] >= c["low"]]
    if len(past) < ABNORMAL_MIN_HISTORY:
        return None
    srt = sorted(past)
    q = srt[min(len(srt) - 1, int(ABNORMAL_QUANTILE * (len(srt) - 1)))]
    med = srt[len(srt) // 2]
    rng = h - lo
    if med > 0 and rng > q and rng >= ABNORMAL_MEDIAN_MULT * med:
        return {"kind": "abnormal range", "time": last.get("time"), "range": rng, "threshold": q, "median": med,
                "detail": f"range {rng / med:.1f}x the usual, above its 99.5th percentile"}
    return None


_COVERAGE_CACHE: dict = {}


def coverage(metas: dict | None = None, max_age_s: float = 600, path=None, hours: dict | None = None) -> list[dict]:
    """Quality report for every stored series (data/candles.db): source, depth, gaps and issues.
    Cached for 10 minutes - it reads every candle."""
    import time
    from src.store import candles as CS
    key = str(path)
    hit = _COVERAGE_CACHE.get(key)
    if hit and time.time() - hit[0] < max_age_s:
        return hit[1]
    metas = metas or {}
    out = []
    for st in CS.stats(path):
        c = CS.load(st["src"], st["code"], st["tf"], path=path)
        rep = check(c, st["tf"], (metas.get(st["code"]) or {}).get("kind", ""), hours=(hours or {}).get(st["code"]))
        try:
            days = round((_t(st["to"]) - _t(st["from"])).total_seconds() / 86400, 1)
        except (TypeError, ValueError):
            days = None
        out.append({"code": st["code"], "tf": st["tf"], "src": st["src"], "days": days, **rep})
    out.sort(key=lambda r: (r["code"], TF_MIN.get(r["tf"], 9999), r["src"]))
    _COVERAGE_CACHE[key] = (time.time(), out)
    return out
