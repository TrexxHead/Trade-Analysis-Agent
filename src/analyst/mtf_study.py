"""S5: a controlled multi-timeframe study on XAUUSD (research only, never live, never a redefinition of an existing rule).

What exists today and is frozen as comparators (S5.01):
* `trend_pullback`: Kora's built-in detector. It runs on H1 with D1/H4 context and is frozen by its module hash.
* Model D (`xau_daily_5am`): your 5 AM New York 4H range, 15m retest entry. It stays a separately versioned comparator.
* Gap: there is no single coded "4H → 1H → 15m" trend rule. The 15m step lives in your manual reading and in
  `ltf.py`'s precision entries. So the study defines that family explicitly below and freezes its baseline (B0).
  Nothing existing is changed.

The family (S5.02), on CLOSED bars only:
* 4H and 1H trend: EMA20 above EMA50 with EMA20 rising over 3 bars means long (short mirrors it).
* Neutral: a flat EMA20 slope (under 0.02 ATR a bar) or no ordering on either timeframe.
* Conflicting: 4H and 1H disagree.
* ADX(14) on 1H is a strength label (25 or more counts as strong). It is never a direction.
* Mean reversion is a separate study and is not mixed in here.

15m definitions (S5.03):
* Retracement: a 15m bar trades within 0.25 ATR of its EMA20, having been at least 0.5 ATR beyond it in the trend
  direction within the previous 8 bars. That bar opens a PARENT opportunity.
* Trigger: within 8 bars (expiry), a 15m close back beyond EMA20 that also breaks the previous bar's extreme.
* Invalidation: a 15m close through EMA50 against the trend before the trigger.
* State lost: the 4H/1H state stops agreeing before the trigger.
* Late: a trigger close more than 0.6 ATR beyond EMA20 is not taken, and is recorded as late.
* Entry: market at the next bar's open, on the shared simulator (sim-1.0, conservative costs).
* Stop: below or above the 10-bar extreme, with a 0.1 ATR buffer.
* Target: 2R. Time limit: 32 bars.
* Features are tested one at a time against B0. These are RSI(14) at the touch, and a range-activity proxy
  (true range / ATR at the trigger, labelled as a proxy).
* VWAP is DISABLED. The Deriv feed has no comparable volume, and a proxy VWAP would not be standard VWAP.

Paired 5m confirmation (S5.04):
* Every 15m parent with a trigger gets a control (enter at the 15m trigger) and a 5m variant. The variant waits up
  to 6 five-minute bars for a 5m close beyond the previous 5m extreme, then enters at the next 5m open, with the same
  stop level.
* The record covers avoided losses, missed winners, no-fills, cost change, MFE/MAE, latency and net R per original
  opportunity (a no-fill is 0R).

Exits (S5.05) are compared only after entries are frozen:
* Stops: structural, ATR or hybrid. Targets: 2R, 1.5R or 3R. Plus a time exit, a 50% partial at 1R then breakeven,
  and a chandelier trail.
* R is always measured against each variant's own initial risk, so risk budgets match.
* A partial is impossible below 2 × the minimum lot and is reported as such.
* A trail set at a bar's close only protects later bars, never the bar it was computed on (the engine's manager
  contract).

Comparisons (S5.06) are a bounded, preregistered series against B0. Each component is tested before any combination,
Holm corrects across the series, every attempt is recorded, and the series stops at its budget.
"""
from __future__ import annotations

import bisect
import hashlib
import json
from datetime import datetime, timedelta, timezone

from src.analyst import ta
from src.sim import engine as E

FAMILY_VERSION = "xau-mtf-1"
P = {"ema_fast": 20, "ema_slow": 50, "slope_bars": 3, "flat_atr": 0.02, "adx_strong": 25.0, "touch_atr": 0.25,
     "away_atr": 0.5, "away_lookback": 8, "expiry": 8, "late_atr": 0.6, "swing_lookback": 10, "stop_buf_atr": 0.1,
     "tp_r": 2.0, "max_hold": 32, "rsi_len": 14, "rsi_long": 45.0, "rsi_short": 55.0, "activity_min": 1.0, "m5_wait": 6}
TF_MIN = {"M5": 5, "M15": 15, "H1": 60, "H4": 240}
UNSUPPORTED = {"vwap": "disabled: the Deriv feed has no comparable volume, so a standard VWAP can't be computed; "
                       "a tick-count or range proxy would not be VWAP"}
SERIES_BUDGET = 12
MIN_LOT_PARTIAL = 2            # a 50% partial needs at least 2 x the minimum lot


def _t(s: str) -> datetime:
    d = datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _close_times(bars: list[dict], tf: str) -> list[str]:
    step = timedelta(minutes=TF_MIN[tf])
    return [(_t(b["time"]) + step).isoformat() for b in bars]


# ------------------------------------------------------------------ S5.02 the 4H/1H state, causally
class HTFState:
    """At any moment, the trend state from the last CLOSED 4H and 1H bars only."""

    def __init__(self, h4: list[dict], h1: list[dict], p: dict = P):
        self.p = p
        self.frames = {}
        for tf, bars in (("H4", h4), ("H1", h1)):
            closes = [b["close"] for b in bars]
            self.frames[tf] = {"close_t": _close_times(bars, tf), "f": ta.ema(closes, p["ema_fast"]),
                               "s": ta.ema(closes, p["ema_slow"]), "atr": ta.atr(bars, 14)}
        self.adx = ta.adx(h1, 14)[0] if len(h1) > 30 else [None] * len(h1)

    def _side(self, tf: str, t: str) -> tuple[str, int]:
        fr = self.frames[tf]
        k = bisect.bisect_right(fr["close_t"], t) - 1
        sb = self.p["slope_bars"]
        if k < sb or fr["s"][k] is None or fr["f"][k - sb] is None or not fr["atr"][k]:
            return "unknown", k
        slope = (fr["f"][k] - fr["f"][k - sb]) / sb
        if abs(slope) < self.p["flat_atr"] * fr["atr"][k]:
            return "neutral", k
        if fr["f"][k] > fr["s"][k] and slope > 0:
            return "long", k
        if fr["f"][k] < fr["s"][k] and slope < 0:
            return "short", k
        return "neutral", k

    def at(self, t: str) -> dict:
        a, _ = self._side("H4", t)
        b, k1 = self._side("H1", t)
        if "unknown" in (a, b):
            st = "unknown"
        elif a == b and a in ("long", "short"):
            st = a
        elif {a, b} == {"long", "short"}:
            st = "conflict"
        else:
            st = "neutral"
        adx = self.adx[k1] if 0 <= k1 < len(self.adx) else None
        return {"state": st, "h4": a, "h1": b, "adx": adx,
                "strength": None if adx is None else ("strong" if adx >= self.p["adx_strong"] else "weak")}


# ------------------------------------------------------------------ S5.03 15m parents
def opportunities(m15: list[dict], h4: list[dict], h1: list[dict], p: dict = P) -> list[dict]:
    """Every parent opportunity with its fate (triggered, expired, invalidated, late, state_lost)."""
    st = HTFState(h4, h1, p)
    closes = [b["close"] for b in m15]
    ef, es = ta.ema(closes, p["ema_fast"]), ta.ema(closes, p["ema_slow"])
    atr, rsi = ta.atr(m15, 14), ta.rsi(closes, p["rsi_len"])
    ct = _close_times(m15, "M15")
    out, busy_until, i, n = [], -1, max(p["ema_slow"], p["swing_lookback"]) + 2, len(m15)
    while i < n - 1:
        a = atr[i]
        if i <= busy_until or not a or ef[i] is None or es[i] is None:
            i += 1
            continue
        s = st.at(ct[i])
        if s["state"] not in ("long", "short"):
            i += 1
            continue
        sign = 1 if s["state"] == "long" else -1
        b = m15[i]
        near = (b["low"] - ef[i] <= p["touch_atr"] * a) if sign > 0 else (ef[i] - b["high"] <= p["touch_atr"] * a)
        away = any(ef[k] is not None and atr[k] and sign * ((m15[k]["high"] if sign > 0 else m15[k]["low"]) - ef[k]) >= p["away_atr"] * atr[k]
                   for k in range(max(0, i - p["away_lookback"]), i))
        if not (near and away):
            i += 1
            continue
        par = {"id": hashlib.sha1(f"{m15[i]['time']}|{sign}".encode()).hexdigest()[:10], "touch_i": i, "touch_time": m15[i]["time"],
               "direction": "long" if sign > 0 else "short", "sign": sign, "rsi": rsi[i], "adx": s["adx"], "strength": s["strength"],
               "status": "expired", "day": m15[i]["time"][:10]}
        last = min(n - 2, i + p["expiry"])
        for j in range(i + 1, min(n - 1, i + 1 + p["expiry"])):
            last = j
            cj = m15[j]
            if st.at(ct[j])["state"] != s["state"]:
                par["status"] = "state_lost"
                break
            if es[j] is not None and sign * (cj["close"] - es[j]) < 0:
                par["status"] = "invalidated"
                break
            if sign * (cj["close"] - ef[j]) > 0 and sign * (cj["close"] - (m15[j - 1]["high"] if sign > 0 else m15[j - 1]["low"])) > 0:
                if atr[j] and sign * (cj["close"] - ef[j]) > p["late_atr"] * atr[j]:
                    par.update(status="late", trigger_i=j)
                    break
                lo = j - p["swing_lookback"] + 1
                ext = min(x["low"] for x in m15[lo:j + 1]) if sign > 0 else max(x["high"] for x in m15[lo:j + 1])
                stop = ext - sign * p["stop_buf_atr"] * atr[j]
                risk = abs(cj["close"] - stop)
                if risk <= 0:
                    par["status"] = "invalid"
                    break
                tr = max(cj["high"] - cj["low"], abs(cj["high"] - m15[j - 1]["close"]), abs(cj["low"] - m15[j - 1]["close"]))
                par.update(status="triggered", trigger_i=j, trigger_time=cj["time"], entry=cj["close"], stop=stop,
                           atr=atr[j], activity=tr / atr[j], hour=_t(cj["time"]).hour)
                busy_until = j + p["max_hold"]
                break
        out.append(par)
        i = busy_until + 1 if par["status"] == "triggered" else last + 1    # one parent per pullback
    return out


# ------------------------------------------------------------------ simulation helpers
def costs(spread: float, atr: float, scenario: str = "conservative") -> E.Costs:
    return E.costs_for(scenario, spread, atr)


def _manager_chandelier(m15, fill_i, sign, mult, atr):
    state = {"ext": None}

    def mgr(k, bar, st):
        # called after bar k (relative to the executable bars) did NOT exit: the new stop applies from the next bar on
        hi = bar["high"] if sign > 0 else bar["low"]
        state["ext"] = hi if state["ext"] is None else (max(state["ext"], hi) if sign > 0 else min(state["ext"], hi))
        return {"stop": state["ext"] - sign * mult * atr}
    return mgr


EXITS = {
    "structural_2r": {"stop": "structural", "tp_r": 2.0},
    "atr_2r": {"stop": "atr", "tp_r": 2.0},
    "hybrid_2r": {"stop": "hybrid", "tp_r": 2.0},
    "structural_1_5r": {"stop": "structural", "tp_r": 1.5},
    "structural_3r": {"stop": "structural", "tp_r": 3.0},
    "time_16": {"stop": "structural", "tp_r": 2.0, "max_hold": 16},
    "partial_1r_be": {"stop": "structural", "tp_r": 1.0, "scale": 0.5, "tp2_r": 3.0},
    "chandelier_2atr": {"stop": "structural", "tp_r": 5.0, "trail_atr": 2.0},
}


def intent_for(m15: list[dict], par: dict, exit_name: str = "structural_2r", p: dict = P, entry=None, known_at=None,
               stop=None) -> tuple[E.Intent, object]:
    ex = EXITS[exit_name]
    sign = par["sign"]
    e = entry if entry is not None else par["entry"]
    a = par["atr"]
    st_struct = stop if stop is not None else par["stop"]
    st_atr = e - sign * 1.5 * a
    st = {"structural": st_struct, "atr": st_atr,
          "hybrid": (min if sign > 0 else max)(st_struct, st_atr) if abs(e - st_struct) <= 2 * a else e - sign * 2 * a}[ex["stop"]]
    risk = abs(e - st)
    tp = e + sign * ex["tp_r"] * risk
    kw = {"max_hold": ex.get("max_hold", p["max_hold"])}
    if ex.get("scale"):
        kw.update(scale_frac=ex["scale"], tp2=e + sign * ex["tp2_r"] * risk)
    it = E.Intent(par["direction"], "market", e, st, tp, known_at or m15[par["trigger_i"]]["time"], **kw)
    mgr = _manager_chandelier(m15, par["trigger_i"], sign, ex["trail_atr"], a) if ex.get("trail_atr") else None
    return it, mgr


def run_parent(m15, par, spread, exit_name="structural_2r", scenario="conservative", p: dict = P) -> E.Outcome:
    it, mgr = intent_for(m15, par, exit_name, p)
    window = m15[par["trigger_i"]: par["trigger_i"] + it.max_hold + 3]
    return E.simulate(window, it, costs(spread, par["atr"], scenario), mgr)


def five_min(m5: list[dict], m15: list[dict], par: dict, spread: float, p: dict = P) -> dict:
    """The 5m confirmation variant of one triggered parent. Returns {status: filled|no_fill|no_data, outcome, latency_min}."""
    t_known = (_t(m15[par["trigger_i"]]["time"]) + timedelta(minutes=15)).isoformat()   # the 15m trigger bar has closed
    times = [b["time"] for b in m5]
    k0 = bisect.bisect_left(times, t_known)
    if k0 >= len(m5) or k0 == 0 or m5[k0]["time"] > (_t(t_known) + timedelta(minutes=10)).isoformat():
        return {"status": "no_data"}
    sign = par["sign"]
    for k in range(k0, min(len(m5) - 1, k0 + p["m5_wait"])):
        b, prev = m5[k], m5[k - 1]
        if sign * (b["close"] - (prev["high"] if sign > 0 else prev["low"])) > 0:
            if sign * (b["close"] - par["stop"]) <= 0:
                return {"status": "no_fill", "why": "beyond the stop"}
            it, _ = intent_for(m15, par, "structural_2r", p, entry=b["close"], known_at=b["time"], stop=par["stop"])
            o = E.simulate(m5[k: k + 4 * it.max_hold + 4], E.Intent(it.direction, "market", it.entry, it.stop, it.tp, it.known_at,
                                                                     max_hold=it.max_hold * 3), costs(spread, par["atr"]))
            lat = (_t(m5[k + 1]["time"]) - _t(m15[par["trigger_i"] + 1]["time"])).total_seconds() / 60
            return {"status": "filled" if o.final else "open", "outcome": o, "latency_min": lat}
    return {"status": "no_fill", "why": f"no 5m confirmation within {p['m5_wait']} bars"}


def partial_feasible(lots: float, min_lot: float = 0.01, step: float = 0.01, frac: float = 0.5) -> bool:
    """A partial close needs both halves to be valid lot sizes."""
    part = round(lots * frac / step) * step
    return lots >= MIN_LOT_PARTIAL * min_lot and part >= min_lot and lots - part >= min_lot - 1e-12


# ------------------------------------------------------------------ S5.06 the bounded comparison series
FILTERS = {
    "adx_strong": ("ADX(14) on 1H >= 25 (strength filter)", lambda par, p: par.get("adx") is not None and par["adx"] >= p["adx_strong"]),
    "rsi_touch": ("RSI(14) at the touch <= 45 long / >= 55 short", lambda par, p: par.get("rsi") is not None and (
        par["rsi"] <= p["rsi_long"] if par["sign"] > 0 else par["rsi"] >= p["rsi_short"])),
    "activity_proxy": ("range-activity PROXY (true range / ATR >= 1.0 at the trigger); not volume", lambda par, p: (par.get("activity") or 0) >= p["activity_min"]),
}
SERIES = ["adx_strong", "rsi_touch", "activity_proxy", "m5_confirm", "atr_2r", "hybrid_2r", "structural_1_5r",
          "structural_3r", "time_16", "partial_1r_be", "chandelier_2atr"]


def spec(name: str, p: dict = P) -> dict:
    """The frozen definition of B0 or one component (for protect.fingerprint)."""
    return {"rules": {"family": FAMILY_VERSION, "component": name, "unsupported": sorted(UNSUPPORTED)},
            "params": p, "timing": {"tfs": ["H4", "H1", "M15"] + (["M5"] if name == "m5_confirm" else [])},
            "scope": {"instruments": ["XAUUSD"]}, "execution": {"engine": E.ENGINE_VERSION, "costs": "conservative"},
            "exit": EXITS.get(name, EXITS["structural_2r"])}


def paired_stats(diffs: list[float], days: list[str]) -> dict:
    from src.governance import robust as RB
    if not diffs:
        return {"n": 0}
    cs = RB.cluster_stats(diffs, days)
    p = RB.conservative_p(diffs, days) if len(diffs) >= 5 else 1.0
    # conservative_p is P(mean <= 0); for "the component is better" we test mean diff > 0
    return {"n": len(diffs), "mean_diff": sum(diffs) / len(diffs), "lo": cs["lo"], "hi": cs["hi"], "n_eff": cs["n_eff"],
            "days": cs["clusters"], "p_better": p}


def freeze_comparators(conn) -> dict:
    """S5.01: register the existing rules as frozen fingerprints, unchanged: the built-in trend_pullback (by module
    hash) and Model D (by its saved parameters)."""
    from src.analyst import setups
    from src.analyst.strategy_fixes import GOLD_DAILY
    from src.governance import lifecycle as LC
    from src.governance import protect as PR
    tp = PR.freeze(conn, {"rules": {"name": "setups.trend_pullback", "module_hash": LC._module_hash(setups)},
                          "timing": {"tf": "H1", "context": ["D1", "H4"]}, "scope": {"instruments": ["XAUUSD"]},
                          "execution": {"engine": E.ENGINE_VERSION}}, "Kora built-in trend_pullback (comparator)", by="kora")
    md = PR.freeze(conn, {"rules": {"name": "smc.model_D"}, "params": GOLD_DAILY["params"], "scope": {"instruments": ["XAUUSD"]},
                          "execution": {"engine": E.ENGINE_VERSION}}, "Model D xau_daily_5am (comparator)", by="kora")
    return {"trend_pullback": tp, "model_d": md}


def run_series(data: dict, spread: float, conn=None, p: dict = P, budget: int = SERIES_BUDGET) -> dict:
    """Run B0 and the bounded series. data = {H4, H1, M15, M5} candle lists. With conn, the series is preregistered
    and every comparison is recorded as a trial (S4)."""
    from src.governance import evaluate as EV
    m15, m5 = data["M15"], data.get("M5") or []
    parents = opportunities(m15, data["H4"], data["H1"], p)
    trig = [x for x in parents if x["status"] == "triggered"]
    base = {}
    for par in trig:
        o = run_parent(m15, par, spread, "structural_2r", "conservative", p)
        if o.final and o.net_r is not None:
            sev = run_parent(m15, par, spread, "structural_2r", "severe", p)
            base[par["id"]] = {"par": par, "o": o, "r": o.net_r, "sev": sev.net_r if sev.final else None}
    fates: dict = {}
    for x in parents:
        fates[x["status"]] = fates.get(x["status"], 0) + 1
    recs = [{"t": v["par"]["trigger_time"], "status": "filled", "r": v["r"], "r_severe": v["sev"], "day": v["par"]["day"],
             "cluster": v["par"]["day"], "direction": v["par"]["direction"], "regime": v["par"]["strength"] or "unknown"}
            for v in base.values()]
    days = (len({x["day"] for x in parents}) or 1)
    out = {"family": FAMILY_VERSION, "params": p, "spread": spread, "parents": len(parents), "fates": fates,
           "baseline": {"metrics": EV.metrics(recs, days=days), "n": len(recs)}, "components": {}, "unsupported": UNSUPPORTED,
           "range": {"from": m15[0]["time"] if m15 else None, "to": m15[-1]["time"] if m15 else None}}
    half = len(recs) // 2
    rs = [r["r"] for r in sorted(recs, key=lambda r: r["t"])]
    out["baseline"]["first_half"] = sum(rs[:half]) / half if half else None
    out["baseline"]["second_half"] = sum(rs[half:]) / (len(rs) - half) if len(rs) - half else None
    pre = fp0 = None
    if conn is not None:
        from src.governance import protect as PR
        out["comparators_frozen"] = freeze_comparators(conn)
        fp0 = PR.fingerprint(spec("B0", p))
        pre = PR.prereg(conn, fp0) or PR.register(conn, spec("B0", p), {
            "hypothesis": "on XAUUSD, a 15m pullback in the direction of agreeing closed 4H/1H EMA trends has positive net expectancy, "
                          "and single components change it measurably",
            "baseline": "B0: structural stop, 2R, 32-bar limit, market at next 15m open, conservative costs",
            "rationale": "trend continuation after shallow pullbacks is a documented behaviour in liquid metals",
            "family": FAMILY_VERSION, "budget": f"{budget} comparisons vs B0, components before combinations",
            "metric": "net R per original opportunity (paired difference vs B0)", "min_effect": "+0.10R per opportunity",
            "regimes": "trend (agreeing 4H/1H), ADX labelled", "risk": "research only", "design": "paired, day-clustered, Holm",
            "stopping": "the series budget", "review_date": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
            "failure_criteria": "Holm-adjusted p >= 0.05 or the 95% range of the paired difference includes 0"},
            author="kora", name="XAU MTF study B0")
    done = 0
    for name in SERIES:
        if done >= budget:
            out["components"][name] = {"status": "not run: series budget reached"}
            continue
        done += 1
        comp = _component(name, base, m15, m5, spread, p)
        out["components"][name] = comp
        if conn is not None:
            from src.governance import protect as PR
            fpc = PR.freeze(conn, spec(name, p), f"XAU MTF {name}", parent_fp=fp0, by="kora")
            PR.record_trial(conn, fpc, "completed", note=json.dumps({k: comp.get(k) for k in ("n", "mean_diff", "p_better")},
                                                                     default=str)[:900], prereg_id=pre["prereg_id"] if pre else None)
    names = [k for k, v in out["components"].items() if v.get("p_better") is not None]
    from src.governance.evaluate import holm
    rej = holm([out["components"][k]["p_better"] for k in names]) if names else []
    for k, r in zip(names, rej):
        out["components"][k]["holm_significant"] = bool(r)
    out["comparisons_run"] = done
    return out


def _component(name, base, m15, m5, spread, p):
    if name in FILTERS:
        label, keep = FILTERS[name]
        diffs, days, kept, removed_w, removed_l = [], [], 0, 0, 0
        for v in base.values():
            k = keep(v["par"], p)
            r_var = v["r"] if k else 0.0             # a filtered-out opportunity is not taken: 0R per original opportunity
            if k:
                kept += 1
            elif v["r"] > 0:
                removed_w += 1
            else:
                removed_l += 1
            diffs.append(r_var - v["r"])
            days.append(v["par"]["day"])
        return {"label": label, "kept": kept, "removed_winners": removed_w, "removed_losers": removed_l, **paired_stats(diffs, days)}
    if name == "m5_confirm":
        diffs, days = [], []
        rec = {"avoided_losses": 0, "missed_winners": 0, "no_fill": 0, "no_data": 0, "filled": 0, "latency_min": [],
               "cost_change_r": [], "mfe_change": [], "mae_change": []}
        for v in base.values():
            f = five_min(m5, m15, v["par"], spread, p)
            if f["status"] == "no_data":
                rec["no_data"] += 1
                continue
            if f["status"] == "filled":
                o = f["outcome"]
                rec["filled"] += 1
                rec["latency_min"].append(f["latency_min"])
                rec["cost_change_r"].append((o.cost_r or 0) - (v["o"].cost_r or 0))
                rec["mfe_change"].append((o.mfe_r or 0) - (v["o"].mfe_r or 0))
                rec["mae_change"].append((o.mae_r or 0) - (v["o"].mae_r or 0))
                r_var = o.net_r
            elif f["status"] == "no_fill":
                rec["no_fill"] += 1
                r_var = 0.0
                if v["r"] < 0:
                    rec["avoided_losses"] += 1
                else:
                    rec["missed_winners"] += 1
            else:
                continue
            diffs.append(r_var - v["r"])
            days.append(v["par"]["day"])
        for k in ("latency_min", "cost_change_r", "mfe_change", "mae_change"):
            xs = rec[k]
            rec[k] = (sum(xs) / len(xs)) if xs else None
        return {"label": "5m confirmation (paired with the 15m control, same stop)", **rec, **paired_stats(diffs, days)}
    if name in EXITS:
        diffs, days, n_open = [], [], 0
        for v in base.values():
            o = run_parent(m15, v["par"], spread, name, "conservative", p)
            if not (o.final and o.net_r is not None):
                n_open += 1
                continue
            diffs.append(o.net_r - v["r"])
            days.append(v["par"]["day"])
        extra = {"partial_note": "needs >= 0.02 lots; impossible at a 0.01-lot position" if name == "partial_1r_be" else None}
        return {"label": f"exit variant {name} on the frozen B0 entries", "unfinished": n_open, **extra, **paired_stats(diffs, days)}
    return {"status": "unknown component"}


def model_d(m15: list[dict], spread: float) -> dict:
    """Model D (your 5 AM range) on the same 15m data: a separately versioned comparator, not part of the series."""
    from src.analyst import smc
    from src.analyst.strategy_fixes import GOLD_DAILY
    from src.analyst.config import by_code
    g = smc.run(m15, GOLD_DAILY["params"], by_code()["XAUUSD"], cost=spread)
    st = g[0]["all"] if g else {}
    return {"version": "xau_daily_5am (unchanged)", "n": st.get("n"), "expectancy": st.get("expectancy"),
            "win_rate": st.get("win_rate"), "engine": g[0].get("engine_version") if g else None}


# ------------------------------------------------------------------ S5.08 linked metals, separate synthetics
def linked_exposure(positions: list[dict]) -> list[dict]:
    """Group same-direction risk in correlated markets (gold with silver and platinum) for portfolio stress."""
    from src.governance.policy import CORRELATED
    groups: dict = {}
    for pos in positions:
        g = next((tuple(sorted(s)) for s in CORRELATED if pos["code"] in s), (pos["code"],))
        k = (g, pos["direction"])
        groups.setdefault(k, {"markets": set(), "direction": pos["direction"], "risk_r": 0.0})
        groups[k]["markets"].add(pos["code"])
        groups[k]["risk_r"] += float(pos.get("risk_r") or 1.0)
    return [{"markets": sorted(v["markets"]), "direction": v["direction"], "risk_r": v["risk_r"],
             "linked": len(v["markets"]) > 1} for v in groups.values()]


SYNTHETICS = ("BOOM1000", "CRASH1000", "BOOM500", "CRASH500", "V75", "V100", "V10S")
FORBIDDEN_SYNTH_FEATURES = ("spike_countdown", "ticks_since_spike", "bars_since_spike", "spike_due", "institutional",
                            "smart_money", "bank_flow", "liquidity_hunt_by_banks")


def check_synthetic_features(code: str, features: list[str]) -> None:
    """Deriv's synthetics are generated by a random process: spike 'countdowns' and institutional narratives are refused."""
    if code not in SYNTHETICS:
        return
    bad = [f for f in features if any(x in f.lower() for x in FORBIDDEN_SYNTH_FEATURES)]
    if bad:
        raise ValueError(f"{code}: unsupported synthetic features {bad} (no spike countdowns or institutional narratives)")


def synthetic_controls(bars: list[dict], hold: int, drift_sign: int, n: int, seed: int, spread: float = 0.0) -> dict:
    """Matched controls for a jump-driven rule: random entries in the drift direction, and random entries either way,
    each held for the same number of bars (time exit), on the shared simulator."""
    import random
    rnd = random.Random(seed)
    out = {"drift": [], "either": []}
    atr = ta.atr(bars, 14)
    for key in ("drift", "either"):
        for _ in range(n * 3):
            if len(out[key]) >= n:
                break
            i = rnd.randrange(20, max(21, len(bars) - hold - 2))
            if not atr[i]:
                continue
            sign = drift_sign if key == "drift" else rnd.choice((1, -1))
            e = bars[i]["close"]
            it = E.Intent("long" if sign > 0 else "short", "market", e, e - sign * 3 * atr[i], e + sign * 100 * atr[i],
                          bars[i]["time"], max_hold=hold)
            o = E.simulate(bars[i: i + hold + 3], it, E.Costs(spread=spread, slip=0.05 * atr[i]))
            if o.final and o.net_r is not None:
                out[key].append(o.net_r)
    return {k: {"n": len(v), "mean_r": sum(v) / len(v) if v else None} for k, v in out.items()}


# ------------------------------------------------------------------ S5.09 no automatic new universes
VENUE_EVIDENCE = ("contract_spec", "fees", "feed")


def admit_venue(code: str, evidence: dict | None) -> dict:
    """A new venue or asset class (crypto exchange, equities, corporate signals) is a distinct instrument that needs
    actual contract, fee and feed evidence, and your decision. Nothing is adopted automatically."""
    missing = [k for k in VENUE_EVIDENCE if not (evidence or {}).get(k)]
    return {"code": code, "admitted": False, "missing": missing,
            "next": "add it yourself in Settings once the contract, fees and a working feed are documented" if not missing
            else "needs " + ", ".join(missing)}
