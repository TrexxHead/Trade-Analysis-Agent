from datetime import datetime, timedelta, timezone

from src.analyst import small_account as SA
from src.analyst.sizing import size_plan

GOLD = {"tick_size": 0.01, "tick_value": 1.0, "volume_min": 0.01, "volume_step": 0.01}   # $1 per $1 move at 0.01 lot


def _cand(entry=2000.0, stop=1990.0, tp1=2020.0, tp2=2030.0, d="long"):
    return {"entry": entry, "stop": stop, "tp1": tp1, "tp2": tp2, "rr1": 2.0, "direction": d}


def test_small_account_gets_a_precision_entry_instead_of_a_skip():
    c = _cand()
    sz = size_plan(c, GOLD, 100.0, 1.0, max_risk_pct=3.0)
    assert sz["tradable"] is False and abs(sz["min_lot_risk"] - 10.0) < 1e-6
    pr = SA.precision(c, sz, 100.0, 3.0, ltf_atr=2.0, ltf="M15", digits=2)
    assert pr["possible"]
    assert pr["risk_usd"] <= 3.0 + 1e-9                 # within the 3% ceiling at 0.01 lot
    assert pr["stop"] > c["stop"] and pr["stop"] < c["entry"]
    assert pr["rr1"] > c["rr1"]                         # same target, tighter stop -> more R
    assert abs(pr["unlock_equity"] - 333.33) < 0.1      # full-size version fits at ~$333
    c["sizing"], c["precision"] = sz, pr
    assert SA.fit(c) == "precision"
    from src.analyst.style import call
    assert "precision entry" in call(c)


def test_no_precision_when_the_stop_would_be_noise():
    c = _cand()
    sz = size_plan(c, GOLD, 20.0, 1.0, max_risk_pct=3.0)  # $0.60 allowed -> 0.6 price units
    pr = SA.precision(c, sz, 20.0, 3.0, ltf_atr=3.0, ltf="M15")
    assert pr["possible"] is False and pr["unlock_equity"] > 300


def test_plan_that_fits_needs_nothing():
    c = _cand()
    sz = size_plan(c, GOLD, 5000.0, 1.0)
    assert SA.precision(c, sz, 5000.0, 3.0, 2.0, "M15") is None
    c["sizing"] = sz
    assert SA.fit(c) == "full"


def test_ladder_and_line():
    reps = {"XAUUSD": {"atr": 10.0}, "V75": {"atr": 2.0}}
    specs = {"XAUUSD": GOLD, "V75": {"tick_size": 0.01, "tick_value": 0.01, "volume_min": 0.001}}
    lad = SA.ladder(reps, specs, 180.0, 3.0)
    assert lad["prev"] == 100 and lad["next"] == 250 and lad["progress"] == 53
    assert [r["code"] for r in lad["fits"]] == ["V75"]
    assert lad["locked"][0]["code"] == "XAUUSD" and lad["locked"][0]["unlock"] == 500.0
    line = SA.ladder_line(lad)
    assert "$250" in line and "XAUUSD (min lot" in line and "unlock" not in line   # no deposit-to-unlock language


def _trades(pnls, start_days=30):
    t0 = datetime.now(timezone.utc) - timedelta(days=start_days)
    return [{"id": str(k), "pnl": p, "close_time": (t0 + timedelta(hours=k)).isoformat()} for k, p in enumerate(pnls)]


def test_risk_steps():
    assert SA.risk_advice(_trades([1, -1, 2]), 100.0, 1.0)["action"] == "hold"        # too few trades
    up = SA.risk_advice(_trades([2, -1, 1.5, 1, -0.5] * 4), 130.0, 1.0)
    assert up["action"] == "up" and up["suggest"] == 1.25
    down = SA.risk_advice(_trades([-3] * 12), 64.0, 1.0)
    assert down["action"] == "down" and down["suggest"] == 0.75
    capped = SA.risk_advice(_trades([2, -1, 1.5, 1, -0.5] * 4), 130.0, 2.0)
    assert capped["action"] == "hold"
