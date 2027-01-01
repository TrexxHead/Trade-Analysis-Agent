"""Kora's autopilot: she invents strategies, tests them honestly, forward-tests the survivors and
promotes or retires them herself. She still never places a trade.

One run (daily by default, inside a time budget, rotating through your watchlist AND the research
universe):

1. IDEAS - random combinations of building blocks (a trend filter, an entry trigger, timing,
   session, stop and exit) on a timeframe for each trading style, plus mutations of her own best
   strategies, plus (with Claude connected) a handful of ideas Claude proposes from what has and
   hasn't worked so far.
2. DISCOVERY (first 50% of history) - most ideas die here: they need >= 25 trades, a positive
   expectancy after spread, and a profit factor above 1.1.
3. ROBUSTNESS - nudge each survivor's numbers (periods, levels, stop) a little; a real edge
   survives its neighbours, a lucky parameter doesn't. 2 of 3 neighbours must stay positive.
4. VALIDATION (next 25%) - must stay positive on data it never saw.
5. HOLDOUT (final 25%) - >= 15 trades, positive, and >= 90% confidence that the average is above zero,
   computed on the holdout trades ONLY (the worse of a day-block bootstrap and a day-clustered t-test),
   after a multiple-testing haircut for every holdout test in the whole lab run plus this family's
   earlier looks at the same window (a holdout seen before is not unseen). Near-duplicates (same trigger + trend filter on the same market/timeframe) are dropped.
6. FORWARD TEST - a strategy that passes is "born" in Training. From then on, every run re-tests
   it ONLY on candles that printed after its birth: a true out-of-sample record. Live scans on
   your watchlist also forward-test it.
7. DECISIONS - Kora only DEMOTES automatically (policy P1). Nothing becomes alertable without a
   qualified cost-aware forward record and your approval on the Governance page. Previously,
   with auto-promote on, the playbook's own numbers acted without waiting for you:
   30 forward results averaging +0.15R -> Live (alerts); negative after 20 or 8 losses in a row ->
   retired. Your own manual Playbook choices from the last 14 days are respected.

Everything is logged (kv 'autopilot') and reported in the evening report and on the Playbook page.
"""
from __future__ import annotations

import copy
import hashlib
import json
import random
import time
from datetime import datetime, timedelta, timezone

from src.analyst import rules as R
from src.store.db import add_decision, kv_get, kv_set

KEY_STRATS = "kora_strategies"
KEY_LOG = "autopilot"
MAX_ACTIVE = 30
BIRTH_CONF = 0.90        # holdout-only confidence (worse of day-block bootstrap and clustered t), after a run-wide
                         # multiple-testing haircut. Raised from 0.80 (Dec 2026): on 30 random walks (1,200 pure-noise
                         # ideas) 0.80 birthed 2 strategies. A per-search haircut still let noise through at 0.90, so the
                         # haircut now counts the whole run (tests/test_research_science.py keeps checking).
MIN_HOLDOUT_N = 15
SLIP_ATR = 0.05          # stop fills land 5% of an ATR beyond the stop (see rules.simulate)
STYLE_TF = {"scalp": ["M5"], "intraday": ["M15", "H1"], "swing": ["H4"]}
BARS = {"M5": 20000, "M15": 20000, "H1": 12000, "H4": 6000}


def _now():
    return datetime.now(timezone.utc)


def ind(key, out=None, shift=0, **params):
    op = {"ind": key, "params": params}
    if out:
        op["out"] = out
    if shift:
        op["shift"] = shift
    return op


def px(f="close", shift=0):
    return {"price": f, **({"shift": shift} if shift else {})}


def v(x):
    return {"value": x}


def c(a, op, b, within=1):
    d = {"a": a, "op": op, "b": b}
    if within > 1:
        d["within"] = within
    return d


# ------------------------------------------------------------------ building blocks (long side; shorts mirror)
def _trend(rnd):
    k = rnd.choice(["none", "above_ema", "ema_stack", "supertrend", "adx"])
    if k == "above_ema":
        n = rnd.choice([50, 100, 200])
        return [c(px(), ">", ind("ema", period=n))], f"above {n} EMA"
    if k == "ema_stack":
        a, b = rnd.choice([(9, 21), (20, 50), (50, 200)])
        return [c(ind("ema", period=a), ">", ind("ema", period=b))], f"{a}/{b} EMA uptrend"
    if k == "supertrend":
        return [c(ind("supertrend", "dir", period=10, mult=3.0), ">", v(0))], "Supertrend up"
    if k == "adx":
        t = rnd.choice([20, 25])
        return [c(ind("adx", "adx", period=14), ">", v(t)), c(ind("adx", "plus", period=14), ">", ind("adx", "minus", period=14))], f"ADX>{t} up"
    return [], "no trend filter"


def _trigger(rnd):
    k = rnd.choice(["rsi", "stoch", "macd0", "macdsig", "ema_cross", "donchian", "bb_reentry", "sweep", "inside", "cci", "willr"])
    if k == "rsi":
        p, x = rnd.choice([(2, 10), (2, 20), (7, 30), (14, 30), (14, 40)])
        return [c(ind("rsi", period=p), "crosses_above", v(x))], f"RSI({p}) back above {x}"
    if k == "stoch":
        x = rnd.choice([20, 30])
        return [c(ind("stoch", "k", k=14, d=3, smooth=3), "crosses_above", v(x))], f"Stoch up through {x}"
    if k == "macd0":
        return [c(ind("macd", "macd", fast=12, slow=26, signal=9), "crosses_above", v(0))], "MACD crosses zero"
    if k == "macdsig":
        return [c(ind("macd", "macd", fast=12, slow=26, signal=9), "crosses_above", ind("macd", "signal", fast=12, slow=26, signal=9)),
                c(ind("macd", "macd", fast=12, slow=26, signal=9), "<", v(0))], "MACD signal cross below zero"
    if k == "ema_cross":
        n = rnd.choice([20, 50, 60])
        return [c(px(), "crosses_above", ind("ema", period=n))], f"close crosses {n} EMA"
    if k == "donchian":
        n = rnd.choice([10, 20, 55])
        return [c(px(), "crosses_above", ind("donchian", "upper", shift=1, period=n))], f"{n}-bar breakout"
    if k == "bb_reentry":
        return [c(px(), "crosses_above", ind("bb", "lower", period=20, mult=2.0))], "back inside lower Bollinger"
    if k == "sweep":
        n = rnd.choice([10, 20, 30])
        return [c(px("low"), "<", ind("lowest", period=n, shift=1)), c(px(), ">", ind("lowest", period=n, shift=1))], f"{n}-bar low sweep & reclaim"
    if k == "inside":
        return [c(px("high", 1), "<", px("high", 2)), c(px("low", 1), ">", px("low", 2)), c(px(), ">", px("high", 1))], "inside-bar breakout"
    if k == "cci":
        return [c(ind("cci", period=20), "crosses_above", v(-100))], "CCI back above -100"
    return [c(ind("willr", period=14), "crosses_above", v(-80))], "Williams %R back above -80"


def _exit(rnd):
    k = rnd.choice(["r15", "r2", "r3", "atr_trail", "ema_trail", "opposite"])
    return {"r15": ({"exit": "fixed_r", "tp_r": 1.5}, "1.5R"), "r2": ({"exit": "fixed_r", "tp_r": 2.0}, "2R"),
            "r3": ({"exit": "fixed_r", "tp_r": 3.0}, "3R"), "atr_trail": ({"exit": "atr_trail", "trail_atr": 3.0}, "ATR trail"),
            "ema_trail": ({"exit": "ema_trail", "trail": 20}, "EMA trail"), "opposite": ({"exit": "opposite"}, "until opposite")}[k]


def _stop(rnd):
    if rnd.random() < 0.5:
        m = rnd.choice([1.0, 1.5, 2.0])
        return {"type": "atr", "mult": m, "max_atr": 4.0}, f"{m} ATR stop"
    b = rnd.choice([5, 10])
    return {"type": "swing", "bars": b, "max_atr": 4.0}, f"swing stop ({b})"


def random_idea(rnd, tf: str) -> dict:
    trend, tname = _trend(rnd)
    trig, gname = _trigger(rnd)
    if rnd.random() < 0.35:
        trig = [{**x, "within": 2} for x in trig[:1]] + trig[1:]
    exit_, ename = _exit(rnd)
    stop, sname = _stop(rnd)
    params = {"entry_tf": tf, "long": trend + trig, "mirror": True, "stop": stop, **exit_,
              "max_hold": {"M5": 36, "M15": 48, "H1": 48, "H4": 30}.get(tf, 48)}
    if tf in ("M5", "M15") and rnd.random() < 0.4:
        params["session"] = rnd.choice([[7, 16], [12, 17]])
    return {"params": params, "label": f"{gname} · {tname} · {sname} · {ename}"}


def mutate(rnd, params: dict) -> dict:
    """A neighbour: nudge one number (period, level, stop, target) by a small step."""
    p = copy.deepcopy(params)
    nums = []

    def walk(o, path):
        if isinstance(o, dict):
            for k, val in o.items():
                if k in ("period", "mult", "tp_r", "bars", "value", "trail_atr", "trail") and isinstance(val, (int, float)) and not isinstance(val, bool):
                    nums.append((o, k))
                walk(val, path + [k])
        elif isinstance(o, list):
            for i, x in enumerate(o):
                walk(x, path + [i])
    walk(p, [])
    if not nums:
        return p
    o, k = rnd.choice(nums)
    val = o[k]
    step = max(1, round(abs(val) * 0.2)) if isinstance(val, int) else round(abs(val) * 0.2 or 0.2, 2)
    o[k] = val + rnd.choice([-1, 1]) * step
    if k in ("period", "bars", "trail") and o[k] < 2:
        o[k] = 2
    return p


# ------------------------------------------------------------------ fast evaluation (indicators computed once per dataset)
def evaluate(ctx: R.Ctx, candles: list[dict], params: dict, meta: dict, cost: float, start: int, end: int | None) -> dict:
    p = R.norm(params)
    sigs = [s for s in R.signals(ctx, p, meta, start) if end is None or s["i"] < end]
    busy, rs, times = -1, [], []
    for s in sigs:
        if s["i"] <= busy:
            continue
        res = R.simulate(ctx, s, p["exit"], p, meta, cost, SLIP_ATR)
        if res is None:
            continue
        r, bars, _ = res
        busy = s["i"] + bars
        rs.append(r)
        times.append(candles[s["i"]]["time"])
    st = R.stats(rs)
    st["rs"], st["times"] = rs, times
    return st


def _good(st: dict, n_min: int, pf_min: float = 1.1, exp_min: float = 0.05) -> bool:
    return st["n"] >= n_min and (st["expectancy"] or 0) > exp_min and (st["pf"] or 0) > pf_min


def _family(s: dict) -> tuple:
    """Same market, timeframe, trigger and trend filter = the same idea, whatever the stop / exit."""
    parts = (s.get("label") or "").split(" · ")
    return (s.get("code"), s.get("tf"), parts[0] if parts else "", parts[1] if len(parts) > 1 else "")


def _sid(params: dict, code: str) -> str:
    return "kora_" + hashlib.sha1((code + json.dumps(params, sort_keys=True)).encode()).hexdigest()[:8]


# ------------------------------------------------------------------ the research pipeline for one dataset
SEARCH_SPEC = {"rules": {"kind": "lab mechanical search", "stages": ["discovery", "robustness", "validation", "holdout"]},
               "params": {"birth_conf": None, "min_holdout_n": None}, "execution": {"engine": None}}


def _record_search(conn, summary: dict, budget_minutes: float) -> str:
    """S4.01/S4.02: the lab's search plan is preregistered (once per plan version) and every run is a recorded trial,
    so 'how many things were tried' always includes the failures."""
    from src.governance import protect as PR
    spec = {**SEARCH_SPEC, "params": {"birth_conf": BIRTH_CONF, "min_holdout_n": MIN_HOLDOUT_N},
            "execution": {"engine": R.ENGINE_VERSION}}
    fp = PR.fingerprint(spec)
    pre = PR.prereg(conn, fp)
    if pre is None:
        pre = PR.register(conn, spec, {
            "hypothesis": "a mechanical search over rule families finds ideas whose holdout expectancy is above zero",
            "baseline": "random-walk null: the same search births nothing at this confidence",
            "rationale": "families encode known market behaviours (trend, breakout, mean reversion); most will fail",
            "family": "lab", "budget": f"{budget_minutes:g} minutes per run; every idea tried is counted in the haircut",
            "metric": "holdout net expectancy (R) on sim-1.0, worse of day-block bootstrap and clustered t",
            "min_effect": f"confidence >= {BIRTH_CONF:g} after the run-wide haircut, n >= {MIN_HOLDOUT_N}",
            "regimes": "all", "risk": "research only; births go to shadow, never live",
            "design": "discovery -> robustness -> validation -> holdout, chronological", "stopping": "time budget",
            "review_date": (_now() + timedelta(days=90)).isoformat(),
            "failure_criteria": "a born idea whose forward record is negative after 20 results is retired"},
            author="kora", name="Kora's lab search plan")
    born = len(summary.get("born") or [])
    PR.record_trial(conn, fp, "completed", note=f"{summary.get('tried', 0)} ideas, {born} born",
                    features={"tried": summary.get("tried"), "born": born}, prereg_id=pre["prereg_id"])
    return pre["prereg_id"]


def _qualifies(conn, s: dict) -> bool:
    try:
        from src.governance import evidence as EV
        return bool(EV.report(conn, f"my:{s['id']}|{s['code']}")["qualifies"])
    except Exception:
        return False


def search(code: str, meta: dict, tf: str, candles: list[dict], cost: float, budget_s: float, seed: int,
           extra_ideas: list[dict] | None = None, n_random: int = 40, conn=None, defer: bool = False) -> dict:
    """Discovery -> robustness -> validation -> holdout on one dataset. With `conn`, every candidate is written to the
    experiment registry (rejects included) and every holdout look to the holdout log (K07-a/b).

    Windows are purged: the last `max_hold` bars before the next window are left out of the earlier one, so no trade
    that was still open can leak results across the boundary (K07-d). Birth confidence comes from the holdout alone,
    resampled by whole days (K07-c), with a multiple-testing haircut that also counts this family's earlier looks at
    the same holdout (a holdout seen before is not unseen).

    With defer=True the birth decision is left to judge(), so run() can haircut for every holdout test in the whole
    lab run (many markets and timeframes), not just this one search's."""
    from src.governance import experiments as EX
    from src.governance.robust import conservative_p, purged_cut
    rnd = random.Random(seed)
    n = len(candles)
    out = {"code": code, "tf": tf, "tried": 0, "discovery": 0, "robust": 0, "validated": 0, "holdout": 0, "born": [],
           "finalists": [], "holdout_tests": 0}
    if n < 1500:
        return out
    a_end, b_end = int(n * 0.5), int(n * 0.75)
    ctx = R.Ctx(candles)
    t0 = time.time()
    ideas = [dict(i, origin=i.get("origin", "claude")) for i in (extra_ideas or [])]
    ideas += [dict(random_idea(rnd, tf), origin="autopilot") for _ in range(n_random)]
    run_id = None
    if conn is not None:
        run_id = EX.start_run(conn, "lab", code, tf, seed=seed, bars=n, dataset=R.dataset_hash(candles),
                              costs={"spread": cost, "slip_atr": SLIP_ATR},
                              windows={"discovery": [candles[210]["time"], candles[a_end - 1]["time"]],
                                       "validation": [candles[a_end]["time"], candles[b_end - 1]["time"]],
                                       "holdout": [candles[b_end]["time"], candles[-1]["time"]], "purge": "max_hold bars"})

    def rec(idea, stage, status, reasons=None, **results):
        if run_id:
            EX.record(conn, run_id, family=_family({**idea, "code": code, "tf": tf}), params=idea["params"],
                      origin=idea.get("origin"), stage=stage, status=status, reasons=reasons, results=results)

    def purge_of(params):
        return int(R.norm(params).get("max_hold", 48) or 48)

    stage, tried_series = [], []
    for idea in ideas:
        if time.time() - t0 > budget_s:
            break
        idea["params"]["entry_tf"] = tf
        try:
            st = evaluate(ctx, candles, idea["params"], meta, cost, 210, purged_cut(a_end, purge_of(idea["params"])))
        except Exception:
            continue
        out["tried"] += 1
        tried_series.append((st["rs"], st["times"]))
        if _good(st, 25):
            out["discovery"] += 1
            stage.append((idea, st))
        else:
            rec(idea, "discovery", "rejected", ["fewer than 25 trades, or expectancy / profit factor too low"], discovery=st)
    robust = []
    for idea, st in stage:
        if time.time() - t0 > budget_s * 1.3:
            rec(idea, "robustness", "not_run", ["time budget ran out"], discovery=st)
            continue
        ok = 0
        for _ in range(3):
            try:
                nb = evaluate(ctx, candles, mutate(rnd, idea["params"]), meta, cost, 210, purged_cut(a_end, purge_of(idea["params"])))
            except Exception:
                continue
            ok += 1 if nb["n"] >= 15 and (nb["expectancy"] or 0) > 0 else 0
        if ok >= 2:
            out["robust"] += 1
            robust.append((idea, st))
        else:
            rec(idea, "robustness", "rejected", [f"only {ok}/3 nudged versions stayed positive"], discovery=st)
    valid = []
    for idea, st in robust:
        vb = evaluate(ctx, candles, idea["params"], meta, cost, a_end, purged_cut(b_end, purge_of(idea["params"])))
        if vb["n"] >= 10 and (vb["expectancy"] or 0) > 0:
            out["validated"] += 1
            valid.append((idea, st, vb))
        else:
            rec(idea, "validation", "rejected", ["not positive on the validation slice (or under 10 trades)"], discovery=st, validation=vb)
    m = max(1, len(valid))
    for idea, st, vb in valid:
        ho = evaluate(ctx, candles, idea["params"], meta, cost, b_end, None)
        prior = 0
        if run_id:
            prior = EX.holdout_look(conn, run_id, code, tf, _family({**idea, "code": code, "tf": tf}), idea["params"],
                                    candles[b_end]["time"], candles[-1]["time"])
        if ho["n"] < MIN_HOLDOUT_N or (ho["expectancy"] or 0) <= 0:
            rec(idea, "holdout", "rejected", [f"holdout {ho['n']} trades, {ho['expectancy'] or 0:+.2f}R"], discovery=st,
                validation=vb, holdout=ho)
            continue
        # confidence from the untouched holdout ONLY (validation trades picked the idea): the worse of a day-block
        # bootstrap and a day-clustered t-test. The multiple-testing haircut is applied in judge(), across every
        # holdout test of the whole lab run when run() defers it, plus this family's earlier looks at the window.
        out["finalists"].append({"idea": idea, "st": st, "vb": vb, "ho": ho, "prior": prior,
                                 "p": conservative_p(ho["rs"], ho["times"])})
    out["holdout_tests"] = len(valid)
    out["run_id"], out["born_at"] = run_id, candles[-1]["time"]
    # how often would picking this search's best discovery idea have picked a loser? (PBO by CSCV, src/governance/overfit.py)
    try:
        from src.governance import overfit as OF
        ser = [x for x in tried_series if x[0]]
        if len(ser) >= 10:
            pb = OF.pbo(OF.block_matrix(ser, candles[210]["time"], candles[a_end - 1]["time"], 8))
            out["pbo"] = None if pb["pbo"] is None else round(pb["pbo"], 3)
            out["pbo_ideas"] = pb["ideas"]
    except Exception:
        pass
    if not defer:
        judge(out, len(valid), code, tf, candles[-1]["time"], conn, run_id)
    if run_id:
        EX.finish_run(conn, run_id, out["tried"], {k: out[k] for k in ("tried", "discovery", "robust", "validated", "holdout")}
                      | {"born": len(out["born"]), "holdout_tests": len(valid), "deferred": defer, "pbo": out.get("pbo")})
    return out


def judge(out: dict, m_total: int, code: str, tf: str, born_at: str, conn=None, run_id: str | None = None) -> list[dict]:
    """Birth decision for a search's holdout finalists, haircut for `m_total` holdout tests (one search's, or the whole
    lab run's) plus each family's earlier looks at the same window. Appends to out['born']; records every verdict."""
    from src.analyst.research import sidak
    from src.governance import experiments as EX
    from src.governance.robust import cluster_stats
    from src.governance import overfit as OF
    born = []
    finalists = out.pop("finalists", [])
    srs = [x for x in (OF.sharpe(f["ho"]["rs"]) for f in finalists) if x is not None]
    var_sr = None
    if len(srs) >= 3:                  # spread of the finalists' holdout Sharpes; else the no-skill variance is used
        m_sr = sum(srs) / len(srs)
        var_sr = sum((x - m_sr) ** 2 for x in srs) / (len(srs) - 1)
    for f in finalists:
        idea, st, vb, ho, prior = f["idea"], f["st"], f["vb"], f["ho"], f["prior"]
        conf = 1 - sidak(f["p"], max(1, m_total) + prior)
        ds = OF.deflated_sharpe(ho["rs"], max(1, m_total) + prior, var_sr)
        fam = _family({**idea, "code": code, "tf": tf})
        res = {"discovery": st, "validation": vb, "holdout": ho}
        if conf < BIRTH_CONF:
            if run_id:
                EX.record(conn, run_id, family=fam, params=idea["params"], origin=idea.get("origin"), stage="holdout",
                          status="rejected", results=res,
                          reasons=[f"confidence {conf * 100:.0f}% after the haircut for {max(1, m_total)} holdout tests "
                                   f"(needs {BIRTH_CONF * 100:.0f}%)" + (f"; holdout already seen {prior}x by this family" if prior else "")])
            continue
        out["holdout"] += 1
        cs = cluster_stats(ho["rs"], ho["times"])
        if run_id:
            EX.record(conn, run_id, family=fam, params=idea["params"], origin=idea.get("origin"), stage="born", status="born",
                      results=res, reasons=[f"holdout {ho['expectancy']:+.2f}R over {ho['n']} trades, {conf * 100:.0f}% confidence "
                                            f"after a haircut for {max(1, m_total)} holdout tests"]
                      + ([f"deflated Sharpe {ds['dsr']:.2f} (below 0.95: the result may be the luck of the best of many tries)"]
                         if ds.get("dsr") is not None and ds["dsr"] < 0.95 else []))
        b = {"id": _sid(idea["params"], code), "code": code, "tf": tf, "params": idea["params"], "origin": idea["origin"],
             "label": idea.get("label", ""), "born": born_at, "created_at": _now().isoformat(),
             "engine_version": R.ENGINE_VERSION, "experiment_run": run_id,
             "evidence": {"discovery": {k: st[k] for k in ("n", "expectancy", "pf", "win_rate")},
                          "validation": {k: vb[k] for k in ("n", "expectancy", "pf", "win_rate")},
                          "holdout": {k: ho[k] for k in ("n", "expectancy", "pf", "win_rate")},
                          "holdout_n_eff": cs["n_eff"], "holdout_days": cs["clusters"], "holdout_prior_looks": prior,
                          "holdout_tests": max(1, m_total), "p_value": round(f["p"], 5),
                          "confidence": round(conf * 100, 1), "tested_ideas": out["tried"],
                          "deflated_sharpe": None if ds.get("dsr") is None else round(ds["dsr"], 3),
                          "sharpe_per_trade": None if ds.get("sr") is None else round(ds["sr"], 3),
                          "search_pbo": out.get("pbo")},
             "forward": {"n": 0, "won": 0, "avg_r": 0.0, "loss_streak": 0}, "status": "training"}
        out["born"].append(b)
        born.append(b)
    return born


def forward_test(s: dict, candles: list[dict], meta: dict, cost: float) -> dict:
    """Results ONLY on candles that printed after the strategy was born."""
    idx = next((i for i, x in enumerate(candles) if x["time"] > s["born"]), None)
    if idx is None or idx > len(candles) - 2:
        return s.get("forward") or {"n": 0, "won": 0, "avg_r": 0.0, "loss_streak": 0}
    ctx = R.Ctx(candles)
    st = evaluate(ctx, candles, s["params"], meta, cost, max(idx, 210), None)
    rs = st["rs"]
    streak = 0
    for r in reversed(rs):
        if r > 0:
            break
        streak += 1
    return {"n": len(rs), "won": sum(1 for r in rs if r > 0), "avg_r": round(sum(rs) / len(rs), 3) if rs else 0.0,
            "loss_streak": streak, "updated": _now().isoformat()}


# ------------------------------------------------------------------ storage
def active(conn) -> list[dict]:
    return [s for s in (kv_get(conn, KEY_STRATS, []) or []) if s.get("status") in ("training", "live")]


def as_strategy(s: dict) -> dict:
    """In the same shape as your saved strategies, so scanning / backtests / the builder all work."""
    name = f"Kora #{s['id'][-4:]} · {s.get('label', '').split(' · ')[0]} · {s['tf']}"
    return {"id": s["id"], "name": name, "template": "rules", "instruments": [s["code"]], "params": R.norm(s["params"]),
            "notes": f"Kora-made ({s.get('origin')}). {s.get('label', '')}. Holdout confidence {s['evidence'].get('confidence')}%.",
            "kora_made": True}


def strategies(conn) -> list[dict]:
    """Kora's active strategies, shaped like yours (for the live scan)."""
    out = []
    for s in active(conn):
        try:
            out.append(as_strategy(s))
        except Exception:
            continue
    return out


def by_id(conn) -> dict[str, dict]:
    return {s["id"]: s for s in (kv_get(conn, KEY_STRATS, []) or [])}


def _claude_ideas(conn, codes: list[str]) -> list[dict]:
    """Ask Claude for a few hypotheses, written in the rule format; only valid ones are kept."""
    from src.analyst import llm
    if not llm.available():
        return []
    res = kv_get(conn, "research") or {}
    lines = []
    for code in codes[:6]:
        for r in ((res.get("instruments") or {}).get(code) or {}).get("rows", [])[:4]:
            o = r.get("oos_stats") or {}
            lines.append(f"{code} {r.get('style')} {r['name']}: {o.get('expectancy')}R over {o.get('n')} unseen trades")
    born = [f"{s['code']} {s['tf']}: {s.get('label')} -> forward {s['forward']}" for s in (kv_get(conn, KEY_STRATS, []) or [])][-10:]
    system = ("You are a quantitative researcher. Propose 4 NEW, different trading-rule hypotheses as JSON only: a list of objects "
              "{\"tf\": one of M5,M15,H1,H4, \"label\": short name, \"long\": [conditions]} where each condition is "
              "{\"a\": operand, \"op\": one of >,<,crosses_above,crosses_below, \"b\": operand, \"within\": optional int}, and an operand is "
              "{\"price\": close|open|high|low, \"shift\": optional int} or {\"value\": number} or "
              "{\"ind\": one of ema,sma,rsi,stoch,macd,bb,donchian,adx,atr,cci,willr,supertrend,highest,lowest,vwap, \"params\": {...}, \"out\": optional output}. "
              "Use only standard parameters. Shorts are mirrored automatically. Prefer ideas with a plausible mechanism (trend persistence, "
              "volatility clustering, liquidity sweeps, session flows). No prose.")
    text = llm._ask(system, "What has been tested so far:\n" + "\n".join(lines + born), effort="low", max_tokens=1500, model=llm.DEEP_MODEL)
    try:
        raw = json.loads(text[text.index("["): text.rindex("]") + 1]) if text else []
    except (ValueError, json.JSONDecodeError):
        return []
    out = []
    for x in raw[:6]:
        try:
            tf = x.get("tf") if x.get("tf") in BARS else "H1"
            params = {"entry_tf": tf, "long": x["long"], "mirror": True, "stop": {"type": "atr", "mult": 1.5, "max_atr": 4.0},
                      "exit": "fixed_r", "tp_r": 2.0, "max_hold": 48}
            p = R.norm(params)
            assert p["long"] and all(cnd.get("op") in R.OPS for cnd in p["long"])
            out.append({"params": params, "label": str(x.get("label", "Claude idea"))[:60], "origin": "claude", "tf": tf})
        except Exception:
            continue
    return out


# ------------------------------------------------------------------ one run
def run(conn, history_fn, cost_fn, settings: dict, budget_minutes: float = 12, seed: int | None = None) -> dict:
    """history_fn(meta, tf, bars) -> candles; cost_fn(code) -> spread."""
    from src.analyst.config import by_code, watchlist_codes
    from src.analyst import playbook as PB
    from src.governance import protect as PR
    history_fn = PR.guarded(conn, history_fn)       # S4.06: reserved final windows never reach the lab
    t0 = time.time()
    cat = by_code()
    codes = [c for c in dict.fromkeys(watchlist_codes(settings) + list(settings.get("research_universe") or [])) if c in cat]
    log = kv_get(conn, KEY_LOG, {}) or {}
    cursor = int(log.get("cursor", 0))
    rnd = random.Random(seed if seed is not None else int(time.time()))
    strats = kv_get(conn, KEY_STRATS, []) or []
    summary = {"at": _now().isoformat(), "engine_version": R.ENGINE_VERSION, "tried": 0, "discovery": 0, "robust": 0, "validated": 0, "born": [], "promoted": [],
               "retired": [], "graduated": [], "instruments": [], "claude_ideas": 0}
    budget = budget_minutes * 60

    # 1) forward-test everything already born (cheap, done first)
    for s in strats:
        if s.get("status") not in ("training", "live"):
            continue
        meta = cat.get(s["code"])
        if not meta or time.time() - t0 > budget * 0.25:
            continue
        try:
            cnd = history_fn(meta, s["tf"], BARS.get(s["tf"], 12000) // 3)
            s["forward"] = forward_test(s, cnd, meta, cost_fn(s["code"]))
        except Exception as e:
            s.setdefault("errors", []).append(str(e)[:120])

    # 2) invent and test new ideas, rotating through the markets
    claude = []
    try:
        claude = _claude_ideas(conn, codes)
    except Exception:
        claude = []
    summary["claude_ideas"] = len(claude)
    pairs = [(code, tf) for code in codes for tfs in STYLE_TF.values() for tf in tfs]
    searches: list[dict] = []
    if pairs:
        i = cursor % len(pairs)
        while time.time() - t0 < budget * 0.9:
            code, tf = pairs[i % len(pairs)]
            i += 1
            meta = cat[code]
            try:
                cnd = history_fn(meta, tf, BARS.get(tf, 12000))
            except Exception:
                cnd = []
            left = budget * 0.9 - (time.time() - t0)
            extra = [x for x in claude if x["tf"] == tf][:2]
            claude = [x for x in claude if x not in extra]
            best_own = [s for s in strats if s["code"] == code and s["tf"] == tf and s.get("status") in ("training", "live")][:2]
            extra += [{"params": mutate(rnd, s["params"]), "label": s.get("label", "") + " (mutation)", "origin": "mutation"} for s in best_own]
            res = search(code, meta, tf, cnd, cost_fn(code), min(left, 120), rnd.randrange(10 ** 9), extra, conn=conn,
                         defer=True)
            for k in ("tried", "discovery", "robust", "validated"):
                summary[k] += res[k]
            summary["instruments"].append(f"{code} {tf}")
            if res.get("pbo") is not None:
                summary.setdefault("pbo", []).append({"market": f"{code} {tf}", "pbo": res["pbo"], "ideas": res.get("pbo_ideas")})
            searches.append(res)
            if i - cursor >= len(pairs):
                break
        log["cursor"] = i % len(pairs)
    # births are judged once the whole run is done: the haircut counts every holdout test across every market
    m_total = sum(r.get("holdout_tests", 0) for r in searches)
    summary["holdout_tests"] = m_total
    known = {s["id"] for s in strats}
    family = {_family(s): s for s in strats if s.get("status") in ("training", "live")}
    for res in searches:
        if not res.get("finalists"):
            continue
        for b in sorted(judge(res, m_total, res["code"], res["tf"], res["born_at"], conn, res.get("run_id")),
                        key=lambda b: -b["evidence"]["confidence"]):
            if b["id"] not in known and _family(b) not in family:     # one per idea family (same trigger + trend)
                family[_family(b)] = b
                strats.append(b)
                summary["born"].append(f"{b['code']} {b['tf']}: {b['label']} ({b['evidence']['confidence']}%)")

    # 3) promote what the forward test has proven; retire what it has disproven; keep the list bounded
    for s in strats:
        f = s.get("forward") or {}
        if s.get("status") == "training" and not s.get("review_flagged_at") and _qualifies(conn, s):
            # Policy P1 / S4.11: no count-based flag and no automatic promotion. Only a fresh sim-1.0 forward record
            # that passes every P1 check flags it for YOUR review on Approvals; it stays in shadow until you approve.
            s["review_flagged_at"] = _now().isoformat()
            summary["graduated"].append(f"{s['code']} {s['tf']}: {s.get('label')} passed the P1 evidence checks - "
                                        "waiting for your review, not approved")
        if s.get("status") in ("training", "live") and ((f.get("n", 0) >= PB.DEMOTE_N and f.get("avg_r", 0) < 0) or f.get("loss_streak", 0) >= 8):
            s["status"], s["retired_at"] = "retired", _now().isoformat()
            summary["retired"].append(f"{s['code']} {s['tf']}: {s.get('label')} (forward {f.get('n')} trades, {f.get('avg_r'):+.2f}R)")
    act = [s for s in strats if s.get("status") in ("training", "live")]
    if len(act) > MAX_ACTIVE:
        for s in sorted(act, key=lambda s: (s.get("forward", {}).get("avg_r", 0), s["evidence"].get("confidence", 0)))[:len(act) - MAX_ACTIVE]:
            s["status"] = "retired"
    kv_set(conn, KEY_STRATS, strats[-300:])

    # 4) automatic DEMOTIONS only (suppressing is always safe); promotion needs your approval (policy P1)
    ap = settings.get("autopilot") or {}
    if ap.get("auto_promote", False):
        summary["promoted"] = apply_suggestions(conn)

    summary["minutes"] = round((time.time() - t0) / 60, 1)
    try:
        summary["prereg_id"] = _record_search(conn, summary, budget_minutes)
    except Exception as e:                   # protection bookkeeping never breaks a lab run
        summary["prereg_error"] = str(e)[:200]
    log["last"] = summary
    named = ("born", "graduated", "retired", "promoted", "pbo")      # keep the names (the weekly recap lists them)
    log["runs"] = ((log.get("runs") or []) + [{k: (v[:5] if k in named else len(v)) if isinstance(v, list) else v
                                               for k, v in summary.items()}])[-60:]
    log["last_at"] = summary["at"]
    kv_set(conn, KEY_LOG, log)
    try:
        from src.governance import experiments as EX
        EX.prune(conn)
    except Exception:
        pass
    conn.execute("DELETE FROM kv WHERE key = 'autopilot_now'")
    conn.commit()
    add_decision(conn, f"AUTOPILOT — tested {summary['tried']} ideas, {len(summary['born'])} new strategies in training", "b",
                 f"{summary['discovery']} passed discovery, {summary['robust']} were robust to small changes, {summary['validated']} held on "
                 f"validation, {len(summary['born'])} passed the untouched holdout. "
                 + (f"Promoted/demoted: {'; '.join(summary['promoted'])}. " if summary["promoted"] else "")
                 + (f"Retired: {'; '.join(summary['retired'])}." if summary["retired"] else ""))
    return summary


def apply_suggestions(conn) -> list[str]:
    from src.analyst import playbook as PB
    store = kv_get(conn, PB.KEY, {}) or {}
    recent = _now() - timedelta(days=14)
    done = []
    for s in PB.suggestions(conn):
        if s["to"] == "live":            # never promote automatically (policy P1)
            continue
        e = (store.get("entries") or {}).get(f"{s['setup']}|{s['code']}") or {}
        if e.get("by") == "you" and e.get("since", "") >= recent.isoformat():
            continue
        PB.set_status(conn, s["setup"], s["code"], s["to"], by="kora")
        done.append(f"{s['name']} on {s['code']}: {s['status']} -> {s['to']} ({s['why']})")
    return done


def due(conn, settings: dict) -> bool:
    ap = settings.get("autopilot") or {}
    if not ap.get("enabled", True):
        return bool(kv_get(conn, "autopilot_now"))
    if kv_get(conn, "autopilot_now"):
        return True
    last = (kv_get(conn, KEY_LOG, {}) or {}).get("last_at")
    return not last or _now() - datetime.fromisoformat(last) > timedelta(hours=float(ap.get("every_hours", 24)))
