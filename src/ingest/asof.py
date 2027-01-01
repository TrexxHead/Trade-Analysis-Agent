"""Point-in-time views of in-memory bars (brief S2.02/S2.03).

A decision at time t may use a bar only once it has CLOSED (open time + timeframe <= t) and, when the bar carries its
arrival time ("available_at"), once it has ARRIVED. A higher-timeframe bar that is still forming at t is never
forward-filled with its eventual close: it is either left out (the default) or handed over separately, named
"provisional", so nothing can mistake it for a finished value.

    bars_t, prov = as_of(bars, "H1", t)               # finished, arrived bars only
    view = mtf(bars_by_tf, t)                         # the same for every timeframe at once
    forming = provisional(bars, "H1", t)              # the forming bar, if you want it, clearly labelled
"""
from __future__ import annotations

from datetime import datetime, timedelta

TF_MIN = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440, "W1": 10080}


def _t(x) -> datetime:
    return x if isinstance(x, datetime) else datetime.fromisoformat(str(x))


def close_time(bar: dict, tf: str) -> datetime:
    return _t(bar["time"]) + timedelta(minutes=TF_MIN.get(tf, 60))


def as_of(bars: list[dict], tf: str, t: datetime, assume_delay_s: float = 0.0) -> tuple[list[dict], dict]:
    """(bars known at t, provenance summary). Bars with no arrival time are a labelled reconstruction:
    assumed to arrive at close + assume_delay_s."""
    out, recon, late = [], 0, 0
    for b in bars or []:
        c = close_time(b, tf)
        if c > t:
            continue
        av = b.get("available_at")
        if av:
            if _t(av) > t:
                late += 1
                continue
        else:
            if c + timedelta(seconds=assume_delay_s) > t:
                continue
            recon += 1
        out.append(b)
    return out, {"tf": tf, "as_of": t.isoformat(), "reconstructed": recon, "excluded_late": late,
                 "prospective": recon == 0}


def provisional(bars: list[dict], tf: str, t: datetime) -> dict | None:
    """The bar forming at t (open <= t < close), labelled. Its values are partial: never a finished close."""
    for b in reversed(bars or []):
        o = _t(b["time"])
        if o <= t < close_time(b, tf):
            return {**b, "provisional": True, "name": f"{tf}_forming", "as_of": t.isoformat()}
        if o <= t:
            break
    return None


def mtf(bars_by_tf: dict, t: datetime, assume_delay_s: float = 0.0) -> tuple[dict, dict]:
    view, meta = {}, {}
    for tf, bars in (bars_by_tf or {}).items():
        view[tf], meta[tf] = as_of(bars, tf, t, assume_delay_s)
    return view, meta


def aggregate(bars: list[dict], from_tf: str, to_tf: str) -> list[dict]:
    """Build higher-timeframe bars from lower ones (bucket by the higher timeframe's open time, UTC-aligned)."""
    step = TF_MIN[to_tf]
    out: dict = {}
    for b in bars:
        t = _t(b["time"])
        mins = (t.hour * 60 + t.minute) if step < 1440 else 0
        start = t.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(minutes=(mins // step) * step)
        k = start.isoformat()
        o = out.get(k)
        if o is None:
            out[k] = {"time": k, "open": b["open"], "high": b["high"], "low": b["low"], "close": b["close"],
                      "volume": b.get("volume") or 0}
        else:
            o["high"], o["low"], o["close"] = max(o["high"], b["high"]), min(o["low"], b["low"]), b["close"]
            o["volume"] = (o["volume"] or 0) + (b.get("volume") or 0)
    return [out[k] for k in sorted(out)]
