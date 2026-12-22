"""Indicator library, rule engine and research engine."""
import math
import random
from datetime import datetime, timedelta, timezone

from src.analyst import indicators as IND
from src.analyst import library as L
from src.analyst import research as RS
from src.analyst import rules as R


def candles(n=1200, seed=1, drift=0.0):
    rnd = random.Random(seed)
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    px, out = 100.0, []
    for i in range(n):
        o = px
        px = max(1, px * (1 + drift + rnd.gauss(0, 0.004)))
        hi, lo = max(o, px) * (1 + abs(rnd.gauss(0, 0.001))), min(o, px) * (1 - abs(rnd.gauss(0, 0.001)))
        out.append({"time": (t0 + timedelta(minutes=15 * i)).isoformat(), "open": o, "high": hi, "low": lo, "close": px, "volume": 1})
    return out


def test_every_indicator_is_causal_and_sized():
    c = candles(400)
    for key in IND.REGISTRY:
        full = IND.compute(key, c)
        cut = IND.compute(key, c[:300])
        for out, series in full.items():
            assert len(series) == len(c), (key, out)
            # value at bar 299 must not change when the future is removed (no lookahead)
            a, b = series[299], cut[out][299]
            assert (a is None and b is None) or math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9), (key, out, a, b)


def test_known_values():
    c = [{"time": f"2026-01-01T{h:02d}:00:00+00:00", "open": v, "high": v, "low": v, "close": v} for h, v in enumerate([1, 2, 3, 4, 5] * 4)]
    assert IND.compute("sma", c, {"period": 5})["value"][4] == 3
    d = IND.compute("donchian", c, {"period": 3})
    assert d["upper"][3] == 3 and d["lower"][3] == 1          # previous 3 candles only
    r = IND.compute("rsi", [{"close": float(i), "high": i, "low": i, "open": i, "time": "2026-01-01T00:00:00+00:00"} for i in range(30)], {"period": 14})
    assert r["value"][-1] == 100                              # only gains


def test_mirror_rules():
    m = R.mirror({"a": {"ind": "rsi", "params": {"period": 2}}, "op": "<", "b": {"value": 10}})
    assert m["op"] == ">" and m["b"]["value"] == 90
    m = R.mirror({"a": {"price": "low"}, "op": "<", "b": {"ind": "ema", "params": {"period": 20}}})
    assert m["a"]["price"] == "high" and m["op"] == ">"
    adx = {"a": {"ind": "adx", "params": {"period": 14}, "out": "adx"}, "op": ">", "b": {"value": 25}}
    assert R.mirror(adx) == adx                               # trend strength isn't directional
    m = R.mirror({"a": {"price": "close"}, "op": "crosses_above", "b": {"ind": "donchian", "out": "upper", "params": {"period": 20}}})
    assert m["op"] == "crosses_below" and m["b"]["out"] == "lower"


def test_rule_backtest_mechanics_and_costs():
    c = candles(1500, seed=4)
    params = {"entry_tf": "M15", "mirror": True, "long": [{"a": {"ind": "ema", "params": {"period": 10}}, "op": "crosses_above",
                                                             "b": {"ind": "ema", "params": {"period": 30}}}],
              "stop": {"type": "atr", "mult": 1.5}, "exit": "fixed_r", "tp_r": 2.0}
    free = R.run(c, params, {"code": "X"}, exits=["fixed_r"])[0]
    paid = R.run(c, params, {"code": "X"}, exits=["fixed_r"], cost=0.05)[0]
    assert free["all"]["n"] > 10 and free["all"]["n"] == paid["all"]["n"]
    assert paid["all"]["total_r"] < free["all"]["total_r"]   # spread is charged
    for t in free["trades"]:
        assert t["r"] >= -1.6 and t["r"] <= 2.0 + 1e-9         # stop/target bounded (gaps aside)
    # trades never overlap within one exit style
    ends = [(t["i"], t["i"] + t["bars"]) for t in free["trades"]]
    assert all(b[0] > a[1] for a, b in zip(ends, ends[1:]))
    bt = R.backtest(c, params, {"code": "X"})
    assert {g["exit"] for g in bt["grid"]} >= {"fixed_r", "fixed_1r", "ema_trail", "atr_trail", "opposite"}


def test_library_presets_all_run():
    c = candles(1500, seed=7)
    for p in L.PRESETS:
        for v in range(len(p["variants"])):
            g = R.run(c, L.preset_params(p["id"], v, "M15"), {"code": "X"}, exits=[R.norm(L.preset_params(p["id"], v, "M15"))["exit"]])
            assert g and "all" in g[0], p["id"]


def test_research_rejects_noise():
    """On a pure random walk, nothing should be promoted (that's the point of the haircut)."""
    hist = {"M15": candles(6000, seed=11), "H1": candles(3000, seed=12)}
    rows, fam = RS.evaluate("X", {"code": "X"}, hist, cost=0.01)
    assert not any(r["promoted"] for r in rows)
    assert all(r["status"] in ("tested", "rejected_is", "no_data") for r in rows)
    assert 0.0 <= RS.bootstrap_p([1, 2, 3]) < 0.05 and RS.bootstrap_p([-1, -2, -1]) > 0.95
    assert math.isclose(RS.sidak(0.05, 1), 0.05) and RS.sidak(0.05, 10) > 0.4


def test_ema_stoch_translates_exactly():
    from src.analyst import strategies as ST
    c = candles(3000, seed=21)
    st = ST.DEFAULT_STRATEGY
    meta = {"code": "CRASH1000"}
    a = next(g for g in ST.backtest(c, st["params"], meta)["grid"] if g["htf"] == "none" and g["exit"] == "fixed_1r")
    rp = {**ST.to_rules(st), "exit": "fixed_1r"}
    b = R.run(c, rp, meta, exits=["fixed_1r"], start=ST.DEFAULT_PARAMS["slow"] + ST.DEFAULT_PARAMS["zone_lookback"] // 2,
                  slip_atr=0.0, engine="legacy")[0]  # the old template engine: same legacy fill model, no slippage
    assert a["all"]["n"] == b["all"]["n"] and a["all"]["total_r"] == b["all"]["total_r"]


def test_paper_rule_exit_matches_backtest(tmp_path):
    from src.analyst import paper
    from src.store.db import kora_connection
    conn = kora_connection(tmp_path / "pr.db")
    paper.reset(conn, 1000)
    c = candles(1500, seed=5)
    params = R.norm({"entry_tf": "M15", "mirror": True, "long": [{"a": {"ind": "ema", "params": {"period": 10}}, "op": "crosses_above",
                                                                   "b": {"ind": "ema", "params": {"period": 30}}}],
                     "stop": {"type": "atr", "mult": 1.5}, "exit": "ema_trail", "trail": 10})
    g = R.run(c, params, {"code": "X"}, exits=["ema_trail"])[0]
    t = next(x for x in g["trades"] if x["i"] + x["bars"] < 1400)
    cand = {"setup": "my:x", "setup_name": "Test", "direction": t["direction"], "entry_type": "market", "entry": t["entry"],
            "stop": t["stop"], "tp1": t["entry"], "tp2": t["entry"], "rule_params": params, "signal_time": c[t["i"]]["time"], "timeframe": "M15"}
    assert paper.open_for_plan(conn, 1, "X", cand, None, 1.0) == 4
    # before the exit candle has printed: still open
    paper.manage_rules(conn, {"X": {"M15": c[:t["i"] + 2]}}, {})
    assert conn.execute("SELECT status FROM paper_trades WHERE policy = 'rule'").fetchone()[0] == "open"
    # with the full history: closes with the backtest's result
    paper.manage_rules(conn, {"X": {"M15": c}}, {})
    row = conn.execute("SELECT status, r FROM paper_trades WHERE policy = 'rule'").fetchone()
    assert row[0] != "open" and abs(row[1] - t["r"]) < 1e-6


def _session_candles(days=40, seed=3):
    """5m candles over several New York sessions with a tradable rhythm."""
    rnd = random.Random(seed)
    t0 = datetime(2026, 9, 1, 0, 0, tzinfo=timezone.utc)
    px, out = 2000.0, []
    for i in range(days * 288):
        t = t0 + timedelta(minutes=5 * i)
        if t.weekday() >= 5:
            continue
        o = px
        px = px + rnd.gauss(0, 0.8)
        out.append({"time": t.isoformat(), "open": o, "high": max(o, px) + abs(rnd.gauss(0, 0.3)),
                    "low": min(o, px) - abs(rnd.gauss(0, 0.3)), "close": px, "volume": 1})
    return out


def test_structure_models_run_causally():
    from src.analyst import smc, ta
    c5 = _session_candles()
    for model, c in (("B", c5), ("A", candles(3000, seed=8)), ("C", candles(3000, seed=9))):
        p = smc.params_for({"engine": "smc", "model": model})
        full = smc.SETUPS[model](c, p, ta.atr(c, 14))
        cut = smc.SETUPS[model](c[:len(c) * 2 // 3], p, ta.atr(c[:len(c) * 2 // 3], 14))
        # setups placed before the cut are identical with or without the future (no lookahead)
        early = [s for s in full if s["placed"] < len(c) * 2 // 3 - 60]
        assert [(s["placed"], round(s["entry"], 6)) for s in early] == [(s["placed"], round(s["entry"], 6)) for s in cut if s["placed"] < len(c) * 2 // 3 - 60]
        for s in full:
            assert s["sign"] * (s["tp"] - s["entry"]) > 0 and s["sign"] * (s["entry"] - s["stop"]) > 0
        g = R.run(c, {"engine": "smc", "model": model, "exit": "fixed_2r"}, {"code": "XAUUSD"}, exits=["fixed_2r"], cost=0.1)[0]
        for t in g["trades"]:
            assert t["r"] <= 2.0 and t["r"] >= -1.5
    assert len(smc.setups_b(c5, smc.params_for({"engine": "smc", "model": "B"}), ta.atr(c5, 14))) > 10


def test_limit_order_rules():
    from src.analyst import smc
    c = [{"time": f"2026-01-01T00:{m:02d}:00+00:00", "open": 10, "high": 10.2, "low": 9.9, "close": 10} for m in range(20)]
    s = {"placed": 0, "sign": 1, "entry": 9.5, "stop": 9.0, "tp": 10.15, "tp2": 11, "expire": 10}
    assert smc.simulate(c, s, "target", 20) is None            # ran to target without retracing -> no trade
    c[3] = {**c[3], "low": 9.4, "high": 10.3}                    # fills, and the fill candle reaches the target...
    assert smc.simulate(c, {**s, "tp": 10.25}, "target", 30) is None      # ...but the target can't count on the fill candle
    c[6] = {**c[6], "high": 10.3}                                         # a later candle reaches it
    r = smc.simulate(c, {**s, "tp": 10.25}, "target", 30)
    assert r is not None and r[1] == 3 and r[1] + r[2] == 6 and r[0] == round((10.25 - 9.5) / 0.5, 3)


def test_structure_engine():
    from src.analyst import structure as SM
    # a clean up-trend with pullbacks, then a sharp reversal
    c, px = [], 100.0
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    path = [1.0] * 8 + [-0.6] * 4 + [1.0] * 8 + [-0.6] * 4 + [1.0] * 8 + [-2.0] * 14
    for i, d in enumerate(path * 3):
        o = px; px += d
        up = px > o
        c.append({"time": (t0 + timedelta(hours=i)).isoformat(), "open": o, "high": (px + 0.2) if up else (o + 0.1),
                  "low": (o - 0.1) if up else (px - 0.2), "close": px})
    r = SM.analyse(c)
    types = [b["type"] for b in r["breaks"]]
    assert "BOS" in types and "CHoCH" in types
    assert r["breaks"][0]["type"] == "BOS"                      # first break has no prior trend to change
    for b in r["breaks"]:
        assert c[b["to"]]["close"] * b["dir"] > b["p"] * b["dir"]  # a break needs a close through the level
    st = r["state"]
    assert st["trend"] in (1, -1) and st["summary"].startswith("Structure")
    # mirrored structure rules use the bearish twin, keep the comparison
    from src.analyst import rules as R
    m = R.mirror({"a": {"ind": "smc", "out": "in_demand"}, "op": ">", "b": {"value": 0}})
    assert m["a"]["out"] == "in_supply" and m["op"] == ">"
    m = R.mirror({"a": {"ind": "smc", "out": "pd_pos"}, "op": "<", "b": {"value": 40}})
    assert m["op"] == ">" and m["b"]["value"] == 60
    pro, con, adj = SM.confluence({**st, "trend": 1, "inside": ["fresh demand (DBR)"], "zone": "discount"}, "long")
    assert pro and adj > 0 and SM.CONFIDENCE_WEIGHT == 0       # reasons are shown, confidence untouched


def test_coach_and_tutor(tmp_path):
    from src.analyst import coach, memory, tutor
    from src.store.db import kora_connection
    c = candles(400, seed=13)
    t = {"id": "t1", "symbol": "XAUUSD", "direction": "buy", "open_time": c[300]["time"], "close_time": c[320]["time"],
         "open_price": c[300]["close"], "close_price": c[320]["close"], "pnl": -1.0, "emotion": "fomo",
         "notes": "chased the break, no stop set", "risk_amount": 1.0}
    rv = coach.review(t, c, None, [], [], "against")
    assert rv["grade"] in "ABCD" and rv["facts"]["mfe_atr"] is not None and rv["facts"]["r"] == -1.0
    joined = " ".join(rv["improve"])
    assert "stop" in joined and "fomo" in joined.lower()               # negated stop + emotion are caught
    assert "ATR" in coach.answer_question(rv, "was my stop ok?")
    conn = kora_connection(tmp_path / "m.db")
    memory.add(conn, rv["lessons"], "t1"); memory.add(conn, rv["lessons"], "t2")
    assert memory.top(conn)["count"] == 2                               # repeats rise to the top
    out = tutor.answer("what is a fair value gap?", "XAUUSD", "M15", c, None)
    assert "Fair value gap" in out["text"]
    box = {"t1": c[100]["time"], "t2": c[140]["time"], "p1": max(x["high"] for x in c[100:141]), "p2": min(x["low"] for x in c[100:141])}
    out = tutor.answer("", "XAUUSD", "M15", c, None, region=box)
    assert out["text"].startswith("Your box covers 41 candles") and out["annotations"][0]["text"] == "Your area"
