"""Brief Step 5: the controlled multi-timeframe study framework (synthetic candles; the real run is in docs/research)."""
import math
import random
from datetime import datetime, timedelta, timezone

import pytest

from src.analyst import mtf_study as MS
from src.ingest import asof as AO
from src.sim import engine as E

UTC = timezone.utc
T0 = datetime(2026, 3, 2, tzinfo=UTC)


def _m5(days=40, seed=4, drift=0.02):
    rnd, out, px, t = random.Random(seed), [], 2000.0, T0
    for k in range(days * 288):
        o = px
        px = px + drift + 1.2 * math.sin(k / 170) * 0.15 + rnd.gauss(0, 0.6)
        out.append({"time": t.isoformat(), "open": round(o, 2), "high": round(max(o, px) + abs(rnd.gauss(0, .3)), 2),
                    "low": round(min(o, px) - abs(rnd.gauss(0, .3)), 2), "close": round(px, 2)})
        t += timedelta(minutes=5)
    return out


@pytest.fixture(scope="module")
def data():
    m5 = _m5()
    return {"M5": m5, "M15": AO.aggregate(m5, "M5", "M15"), "H1": AO.aggregate(m5, "M5", "H1"), "H4": AO.aggregate(m5, "M5", "H4")}


def test_htf_state_neutral_conflict_and_closed_bars_only():
    def bars(tf_min, n, step, start=2000.0):
        return [{"time": (T0 + timedelta(minutes=tf_min * k)).isoformat(), "open": start + step * k, "high": start + step * k + 1,
                 "low": start + step * k - 1, "close": start + step * k + step} for k in range(n)]
    up4, up1, dn1, flat1 = bars(240, 80, 2.0), bars(60, 320, 0.5), bars(60, 320, -0.5), bars(60, 320, 0.0)
    t = (T0 + timedelta(hours=300)).isoformat()
    assert MS.HTFState(up4, up1).at(t)["state"] == "long"
    assert MS.HTFState(up4, dn1).at(t)["state"] == "conflict"
    assert MS.HTFState(up4, flat1).at(t)["state"] == "neutral"
    st = MS.HTFState(up4, up1)
    # at 10:35 the 1H bar opened 10:00 isn't closed: the state uses the 09:00 bar
    k_before = st._side("H1", (T0 + timedelta(hours=10, minutes=35)).isoformat())[1]
    assert up1[k_before]["time"] == (T0 + timedelta(hours=9)).isoformat()


def test_parents_have_explicit_fates_and_triggered_ones_have_plans(data):
    par = MS.opportunities(data["M15"], data["H4"], data["H1"])
    assert par and {p["status"] for p in par} <= {"triggered", "expired", "invalidated", "late", "state_lost", "invalid"}
    for p in par:
        if p["status"] == "triggered":
            assert p["sign"] * (p["entry"] - p["stop"]) > 0 and p["trigger_i"] > p["touch_i"]
            assert p["trigger_i"] - p["touch_i"] <= MS.P["expiry"]
    trig = [p for p in par if p["status"] == "triggered"]
    for a, b in zip(trig, trig[1:]):
        assert b["touch_i"] > a["trigger_i"] + MS.P["max_hold"]                 # no overlapping trades


def test_parents_never_see_the_future(data):
    cut = len(data["M15"]) * 2 // 3
    t_cut = data["M15"][cut]["time"]
    full = MS.opportunities(data["M15"], data["H4"], data["H1"])

    def mutate(bs):
        return [b if b["time"] < t_cut else {**b, "open": b["open"] + 50, "high": b["high"] + 80, "low": b["low"] + 20,
                                               "close": b["close"] + 60} for b in bs]
    alt = MS.opportunities(mutate(data["M15"]), mutate(data["H4"]), mutate(data["H1"]))
    early = lambda ps: [(p["touch_time"], p["status"]) for p in ps if p.get("trigger_i", p["touch_i"]) + MS.P["expiry"] < cut - 20]  # noqa: E731
    assert early(full) == early(alt) and early(full)


def test_vwap_is_explicitly_disabled_and_proxies_are_labelled():
    assert "vwap" in MS.UNSUPPORTED and "no comparable volume" in MS.UNSUPPORTED["vwap"]
    assert "PROXY" in MS.FILTERS["activity_proxy"][0] and "not volume" in MS.FILTERS["activity_proxy"][0]
    assert "vwap" not in MS.SERIES


def test_five_minute_variant_is_paired_and_records_no_fills(data):
    par = [p for p in MS.opportunities(data["M15"], data["H4"], data["H1"]) if p["status"] == "triggered"]
    res = [MS.five_min(data["M5"], data["M15"], p, 0.35) for p in par]
    assert res and {r["status"] for r in res} <= {"filled", "no_fill", "no_data", "open"}
    for p, r in zip(par, res):
        if r["status"] == "filled":
            o = r["outcome"]
            assert o.fill_time > data["M15"][p["trigger_i"]]["time"]                # only after the 15m trigger closed
            assert r["latency_min"] >= 0
    assert MS.five_min([], data["M15"], par[0], 0.35)["status"] == "no_data"


def test_exit_variants_use_frozen_entries_and_their_own_risk(data):
    par = [p for p in MS.opportunities(data["M15"], data["H4"], data["H1"]) if p["status"] == "triggered"][0]
    entries = set()
    for name in MS.EXITS:
        it, mgr = MS.intent_for(data["M15"], par, name)
        entries.add((it.entry, it.known_at))
        assert it.direction == par["direction"] and (mgr is not None) == bool(MS.EXITS[name].get("trail_atr"))
        assert abs(it.tp - it.entry) == pytest.approx(MS.EXITS[name]["tp_r"] * abs(it.entry - it.stop))
    assert len(entries) == 1                                                    # one frozen entry for every exit


def test_trail_never_protects_the_bar_it_was_computed_on():
    known = "2026-01-01T00:00:00+00:00"
    bars = [{"time": "2026-01-01T01:00:00+00:00", "open": 100, "high": 104, "low": 99.5, "close": 103.5},
            {"time": "2026-01-01T02:00:00+00:00", "open": 103.5, "high": 103.6, "low": 98.0, "close": 98.5}]
    par = {"sign": 1, "direction": "long", "entry": 100.0, "stop": 99.0, "atr": 1.0, "trigger_i": 0}
    it, mgr = MS.intent_for([{"time": known}], par, "chandelier_2atr")
    o = E.simulate(bars, it, E.Costs(spread=0.0, slip=0.0), mgr)
    # bar 1 high 104 -> trail 102 applies from bar 2 on; bar 2 opens 103.5 then falls through 102: stopped at 102, +2R
    assert o.exit_reason == "stop_trailed" and o.exit_price == pytest.approx(102.0)
    assert MS.partial_feasible(0.01) is False and MS.partial_feasible(0.02) is True


def test_series_is_bounded_preregistered_and_corrected(data, tmp_path):
    from src.governance import protect as PR
    from src.store.db import get_connection
    conn = get_connection(tmp_path / "s.db")
    res = MS.run_series(data, 0.35, conn=conn, budget=4)
    ran = [k for k, v in res["components"].items() if "n" in v]
    skipped = [k for k, v in res["components"].items() if v.get("status", "").startswith("not run")]
    assert len(ran) == 4 and len(skipped) == len(MS.SERIES) - 4 and res["comparisons_run"] == 4
    assert all("holm_significant" in res["components"][k] for k in ran if res["components"][k].get("p_better") is not None)
    fp0 = PR.fingerprint(MS.spec("B0"))
    assert PR.prereg(conn, fp0) is not None and PR.trial_count(conn, fp0) == 4    # every comparison recorded
    assert res["baseline"]["metrics"]["opportunities"] == res["baseline"]["n"]
    fr = res["comparators_frozen"]                                                # S5.01: existing rules frozen, unchanged
    assert PR.strategy(conn, fr["trend_pullback"]) and PR.strategy(conn, fr["model_d"])
    assert MS.freeze_comparators(conn) == fr                                      # same rules -> same fingerprints


def test_filters_count_skipped_opportunities_as_zero(data):
    base = {}
    m15 = data["M15"]
    for p in [p for p in MS.opportunities(m15, data["H4"], data["H1"]) if p["status"] == "triggered"]:
        o = MS.run_parent(m15, p, 0.35)
        if o.final:
            base[p["id"]] = {"par": p, "o": o, "r": o.net_r, "sev": None}
    c = MS._component("rsi_touch", base, m15, data["M5"], 0.35, MS.P)
    assert c["kept"] + c["removed_winners"] + c["removed_losers"] == len(base) == c["n"]


def test_gold_and_silver_exposure_is_linked():
    groups = MS.linked_exposure([{"code": "XAUUSD", "direction": "long", "risk_r": 1}, {"code": "XAGUSD", "direction": "long", "risk_r": 1},
                                 {"code": "V75", "direction": "long", "risk_r": 1}])
    metals = [g for g in groups if "XAUUSD" in g["markets"]][0]
    assert metals["linked"] and metals["risk_r"] == 2 and [g for g in groups if g["markets"] == ["V75"]][0]["linked"] is False


def test_synthetics_refuse_spike_countdowns_and_get_matched_controls():
    with pytest.raises(ValueError, match="spike"):
        MS.check_synthetic_features("BOOM1000", ["ema_cross", "bars_since_spike"])
    with pytest.raises(ValueError):
        MS.check_synthetic_features("CRASH1000", ["institutional_order_block"])
    MS.check_synthetic_features("XAUUSD", ["bars_since_spike"])                    # only synthetics are restricted
    bars = _m5(days=6, seed=2, drift=-0.01)
    ctl = MS.synthetic_controls(bars, hold=24, drift_sign=-1, n=30, seed=1, spread=0.2)
    assert ctl["drift"]["n"] >= 20 and ctl["either"]["n"] >= 20


def test_no_automatic_adoption_of_new_universes_or_venues(tmp_path):
    from src.analyst.config import get_settings, watchlist_codes
    from src.store.db import get_connection
    v = MS.admit_venue("BTC-PERP@someexchange", {"fees": "0.05%"})
    assert v["admitted"] is False and set(v["missing"]) == {"contract_spec", "feed"}
    assert MS.admit_venue("TSLA", {"contract_spec": "x", "fees": "y", "feed": "z"})["admitted"] is False
    conn = get_connection(tmp_path / "u.db")
    s = get_settings(conn)
    wl = watchlist_codes(s)
    assert "BTCUSD" in (s.get("research_universe") or []) and "BTCUSD" not in wl   # research only, never alerted
    assert not any(c in wl for c in ("TSLA", "AAPL", "ETHUSD"))
