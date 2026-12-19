"""K02-f: every consumer of the shared simulator gives the same fill and result for the same intent and candles."""
import random
from datetime import datetime, timedelta, timezone

import pytest

from src.analyst import calibration as CAL
from src.analyst import rules as R
from src.analyst import smc
from src.sim import engine as E


def _candles(n=400, seed=7):
    rnd = random.Random(seed)
    t0 = datetime(2026, 3, 2, tzinfo=timezone.utc)
    out, px = [], 100.0
    for k in range(n):
        o = px
        px = max(1.0, px + rnd.gauss(0.02, 0.6))
        hi, lo = max(o, px) + abs(rnd.gauss(0, 0.3)), min(o, px) - abs(rnd.gauss(0, 0.3))
        out.append({"time": (t0 + timedelta(hours=k)).isoformat(), "open": o, "high": hi, "low": lo, "close": px})
    return out


@pytest.mark.parametrize("i,direction", [(60, "long"), (90, "short"), (150, "long"), (222, "short"), (300, "long")])
def test_market_intent_identical_in_every_consumer(i, direction):
    c = _candles()
    sign = 1 if direction == "long" else -1
    entry = c[i]["close"]
    risk = 1.2
    stop, tp = entry - sign * risk, entry + sign * 2 * risk
    spread, slip, hold = 0.1, 0.03, 48

    ref = E.simulate(c, E.Intent(direction=direction, entry_type="market", entry=entry, stop=stop, tp=tp,
                                 known_at=c[i]["time"], max_hold=hold), E.Costs(spread=spread, slip=slip))
    assert ref.final and ref.fill_time == c[i + 1]["time"]         # fills on the next bar, never the signal bar

    ctx = R.Ctx(c)
    atr = ctx.atr[i]
    rr = R.simulate_outcome(ctx, {"i": i, "sign": sign, "direction": direction, "entry": entry, "stop": stop, "risk": risk},
                            "fixed_r", {"tp_r": 2.0, "max_hold": hold}, {"code": "X"}, spread, slip / atr)
    sm = smc.simulate_outcome(c, {"placed": i, "sign": sign, "entry": entry, "stop": stop, "tp": tp, "market": True},
                              "target", hold, spread, slip)
    cal = CAL.simulate(c, i, {"direction": direction, "entry_type": "market", "entry": entry, "stop": stop, "tp1": tp},
                       slip, spread)

    for o in (rr[3], sm[4]):
        assert (o.fill_time, o.fill_price, o.exit_time, o.exit_price, o.exit_reason) == \
               (ref.fill_time, ref.fill_price, ref.exit_time, ref.exit_price, ref.exit_reason)
    assert rr[0] == sm[0] == cal == ref.net_r


def test_limit_intent_identical_in_smc_and_calibration():
    c = _candles(seed=11)
    for i in range(40, 360, 17):
        entry = c[i]["close"] - 0.4
        stop, tp = entry - 1.0, entry + 2.0
        ref = E.simulate(c, E.Intent(direction="long", entry_type="limit", entry=entry, stop=stop, tp=tp,
                                     known_at=c[i]["time"], fill_bars=CAL.LIMIT_FILL_BARS, max_hold=CAL.MAX_HOLD_BARS),
                         E.Costs(spread=0.05, slip=0.02))
        sm = smc.simulate(c, {"placed": i, "sign": 1, "entry": entry, "stop": stop, "tp": tp,
                              "expire": i + CAL.LIMIT_FILL_BARS}, "target", CAL.MAX_HOLD_BARS, 0.05, 0.02)
        cal = CAL.simulate(c, i, {"direction": "long", "entry_type": "limit", "entry": entry, "stop": stop, "tp1": tp}, 0.02, 0.05)
        if ref.status == "unfilled" or not ref.final:
            assert sm is None and cal is None
        else:
            assert sm[0] == cal == ref.net_r


def test_results_carry_engine_version_and_dataset():
    c = _candles(600)
    params = R.norm({"entry_tf": "H1", "mirror": True,
                     "long": [{"a": {"ind": "ema", "params": {"period": 10}}, "op": "crosses_above",
                               "b": {"ind": "ema", "params": {"period": 30}}}],
                     "stop": {"type": "atr", "mult": 1.5}, "exit": "fixed_2r"})
    g = R.run(c, params, {"code": "X"}, exits=["fixed_2r"], cost=0.05)[0]
    assert g["engine_version"] == E.ENGINE_VERSION and g["dataset"] == R.dataset_hash(c) and g["cost"]["spread"] == 0.05
    assert R.run(c, params, {"code": "X"}, exits=["fixed_2r"], engine="legacy")[0]["engine_version"] == "legacy"
    bt = R.backtest(c, params, {"code": "X"}, 0.05)
    assert bt["engine_version"] == E.ENGINE_VERSION and bt["dataset"]
    # the dataset hash changes when the candles change
    c2 = [dict(x) for x in c]
    c2[-1]["close"] += 1
    assert R.dataset_hash(c2) != R.dataset_hash(c)
    # every trade's net R is never better than its gross R (costs are charged once)
    assert all(t["r"] <= t["gross_r"] + 1e-9 for t in g["trades"])


def test_commission_is_charged_in_r():
    c = _candles()
    it = E.Intent(direction="long", entry_type="market", entry=c[50]["close"], stop=c[50]["close"] - 1.0,
                  tp=c[50]["close"] + 2.0, known_at=c[50]["time"])
    a = E.simulate(c, it, E.Costs(spread=0.0))
    b = E.simulate(c, it, E.Costs(spread=0.0, commission=0.1))
    assert a.final and round(a.net_r - b.net_r, 6) == 0.1


@pytest.mark.parametrize("i,direction", [(60, "long"), (90, "short"), (222, "short")])
def test_forward_resolver_matches_the_engine(i, direction):
    """S3.11: the forward (evidence) resolver gives the engine's conservative result for the same plan."""
    from src.governance import forward as FW
    c = _candles()
    sign = 1 if direction == "long" else -1
    entry = c[i]["close"]
    stop, tp = entry - sign * 1.2, entry + sign * 2.4
    plan = {"direction": direction, "entry_type": "market", "entry": entry, "stop": stop, "tp1": tp,
            "known_at": c[i]["time"], "created_at": c[i]["time"], "spread_at_signal": 0.1, "atr_at_signal": 0.8}
    ref = E.simulate(c, E.Intent(direction, "market", entry, stop, tp, c[i]["time"]), E.costs_for("conservative", 0.1, 0.8))
    o = FW.resolve(c, plan)
    assert o is not None and o["net_r"] == ref.net_r and o["fill_time"] == ref.fill_time and o["exit_reason"] == ref.exit_reason
