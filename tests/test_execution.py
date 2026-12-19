"""Brief Step 3: per-leg execution ledger, signed adverse fill error, delay split, report, investigations, bounds."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.governance import execution as EX
from src.ops import sandbox as SB
from src.sim import engine as E

UTC = timezone.utc
SPEC = {"tick_size": 0.01, "tick_value": 1.0}       # 1 lot: 0.01 move = 1 account-currency unit (fixture)


# ---------------------------------------------------------------- pure measurements (Q3.6, Q3.10)
def test_signed_adverse_error_plus_plus_minus_unknown():
    assert EX.adverse("buy", 101, 100) == 1          # paid more on a buy: worse
    assert EX.adverse("sell", 99, 100) == 1          # received less on a sell: worse
    assert EX.adverse("buy", 99, 100) == -1          # better than expected
    assert EX.adverse("sell", 99, None) is None      # no expected price: unknown, never zero
    with pytest.raises(ValueError):
        EX.adverse("sideways", 1, 1)


def test_tick_value_conversion_and_missing_risk():
    cash, note = EX.to_cash(1.0, 0.1, 0.01, 1.0)
    assert cash == pytest.approx(10.0) and note is None
    assert EX.to_cash(1.0, 0.1, 0.01, 1.0, "EUR", "USD")[0] is None          # no conversion rate: unknown
    assert "conversion unknown" in EX.to_cash(1.0, 0.1, 0.01, 1.0, "EUR", "USD")[1]
    assert EX.to_cash(1.0, 0.1, 0.01, 1.0, "EUR", "USD", 0.5)[0] == pytest.approx(5.0)
    assert EX.to_cash(1.0, 0.1, None, 1.0) == (None, "tick value or size unknown")
    assert EX.to_r(10.0, None) == (None, "planned cash risk missing")
    assert EX.to_r(10.0, 40.0) == (0.25, None)


def test_delay_is_separated_when_known_and_combined_otherwise():
    base = {"leg_kind": "entry", "side": "buy", "actual_price": 2651.0, "benchmark_ask": 2650.4, "benchmark_bid": 2650.0,
            "decision_at": "2026-12-16T14:00:00+00:00", "deal_time": "2026-12-16T14:06:00+00:00"}
    sep = EX.delay({**base, "delivered_at": "2026-12-16T14:01:00+00:00", "delivery_ask": 2650.7, "delivery_bid": 2650.3})
    assert sep["delay_basis"] == "separated" and sep["decision_to_delivery_s"] == 60 and sep["delivery_to_fill_s"] == 300
    assert sep["delay_cost"] == pytest.approx(0.3) and sep["execution_cost"] == pytest.approx(0.3)
    comb = EX.delay(base)
    assert comb["delay_basis"] == "combined" and comb["implementation_shortfall"] == pytest.approx(0.6)
    assert "delay_cost" not in comb                                       # never both: no double counting


def test_vwap_and_intent_totals_count_each_leg_once():
    legs = [
        {"leg_kind": "entry", "side": "buy", "volume": 0.2, "actual_price": 100.0, "expected_price": 99.9, **SPEC,
         "planned_risk_cash": 200.0},
        {"leg_kind": "partial_exit", "side": "sell", "volume": 0.1, "actual_price": 102.0, "expected_price": 102.0, **SPEC,
         "planned_risk_cash": 200.0},
        {"leg_kind": "exit", "side": "sell", "volume": 0.1, "actual_price": 98.8, "expected_price": 99.0, **SPEC,
         "planned_risk_cash": 200.0},
    ]
    tot = EX.intent_totals(legs)
    each = [EX.measure(x)["adverse_cash"] for x in legs]
    assert tot["adverse_cash"] == pytest.approx(sum(each)) and tot["adverse_cash"] == pytest.approx(2.0 + 0.0 + 2.0)
    assert tot["exit_vwap"] == pytest.approx(100.4) and tot["open_volume"] == 0
    assert tot["adverse_r"] == pytest.approx(4.0 / 200.0)


# ---------------------------------------------------------------- ledger built from read-only deals
def _env(tmp_path, mode="live"):
    from src.governance import gate as G
    conn = SB.env_db(tmp_path / "x.db")
    if mode == "demo":
        from src.store.db import kv_set
        kv_set(conn, "account", {"login": 1, "type": "DEMO", "equity": 1000})
    env = G.Env.load(conn, source="mt5", now=SB.NOW)
    G.evaluate_report(env, SB.report(), SB.META, SB.last_bar(SB.NOW))
    sig = dict(conn.execute("SELECT * FROM gov_signals ORDER BY first_seen_at DESC LIMIT 1").fetchone())
    conn.execute("INSERT INTO kora_plans (dedupe_key, code, setup, direction, entry_type, entry, stop, tp1, created_at, status, "
                 "signal_id, spread_at_signal, atr_at_signal, fill_price, engine_version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 ("ex1", "XAUUSD", "trend_pullback", "long", "market", 2650.0, 2640.0, 2670.0, SB.NOW.isoformat(), "open",
                  sig["signal_id"], 0.4, 8.0, 2650.6, E.ENGINE_VERSION))
    conn.commit()
    return conn, sig


def _deal(ticket, kind, side, price, vol, minutes, reason=None, pos=777):
    return {"id": str(ticket), "type": "DEAL_TYPE_BUY" if side == "buy" else "DEAL_TYPE_SELL", "entryType": kind,
            "positionId": str(pos), "time": (SB.NOW + timedelta(minutes=minutes)).isoformat(), "symbol": "XAUUSD",
            "volume": vol, "price": price, "profit": 0.0, "commission": -0.5, "swap": 0.0, "reason": reason}


def _trade(deals, tid="mt:777"):
    return {"id": tid, "symbol": "XAUUSD", "account_id": "A", "raw_json": json.dumps({"deals": deals})}


def test_partial_exits_vwap_gap_and_no_invented_fills(tmp_path):
    conn, sig = _env(tmp_path)
    deals = [_deal(9001, "DEAL_ENTRY_IN", "buy", 2651.0, 0.10, 5),
             _deal(9002, "DEAL_ENTRY_OUT", "sell", 2670.0, 0.04, 90, reason=5),          # TP on part
             _deal(9003, "DEAL_ENTRY_OUT", "sell", 2638.5, 0.06, 140, reason=4)]         # stop gapped 1.5 through
    legs = EX.build_legs(conn, _trade(deals), "XAUUSD", "live", SPEC, "USD")
    assert [x["leg_kind"] for x in legs] == ["entry", "partial_exit", "exit"]               # only what the broker reported
    assert all(x["intent_id"] == sig["signal_id"] and x["match_quality"] == "heuristic" for x in legs)
    ent, part, ex = (EX.measure(x) for x in legs)
    assert legs[0]["expected_basis"] == "quote at decision" and legs[0]["expected_price"] == pytest.approx(2650.4)
    assert ent["adverse_price"] == pytest.approx(0.6)                                       # paid 0.6 above the decision ask
    assert part["adverse_price"] == pytest.approx(0.0) and legs[1]["expected_basis"] == "planned target"
    assert ex["adverse_price"] == pytest.approx(1.5) and legs[2]["expected_basis"] == "planned stop"   # the gap, measured
    assert legs[2]["assumed_adverse"] == pytest.approx(0.05 * 8.0)                          # what the sim allowed
    assert legs[0]["paper_price"] == 2650.6 and legs[0]["planned_risk_cash"] == pytest.approx(10 / 0.01 * 1.0 * 0.10)
    assert EX.intent_totals(EX.legs(conn))["exit_vwap"] == pytest.approx((2670 * .04 + 2638.5 * .06) / .10)


def test_duplicates_are_one_leg_and_no_broker_identifiers_are_stored(tmp_path):
    conn, _ = _env(tmp_path)
    deals = [_deal(424242, "DEAL_ENTRY_IN", "buy", 2651.0, 0.10, 5), _deal(424243, "DEAL_ENTRY_OUT", "sell", 2660.0, 0.10, 50)]
    assert len(EX.build_legs(conn, _trade(deals), "XAUUSD", "live", SPEC)) == 2
    assert EX.build_legs(conn, _trade(deals), "XAUUSD", "live", SPEC) == []                # same deals again: nothing new
    assert len(EX.legs(conn)) == 2
    values = {str(v) for leg in EX.legs(conn) for v in leg.values() if v is not None}
    assert not values & {"424242", "424243", "777", "mt:777"}                               # no raw identifiers stored
    assert EX.ref(conn, "deal", "424242") == EX.legs(conn)[0]["ref_hash"]                   # stable on this PC
    assert EX.legs(conn)[2:] == [] and EX.legs(conn)[1]["expected_basis"].startswith("manual close")


def test_ledger_is_append_only(tmp_path):
    conn, _ = _env(tmp_path)
    EX.build_legs(conn, _trade([_deal(1, "DEAL_ENTRY_IN", "buy", 2651.0, 0.1, 5)]), "XAUUSD", "live", SPEC)
    for sql in ("UPDATE exec_legs SET actual_price = 1", "DELETE FROM exec_legs"):
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(sql)


def test_account_mismatch_unmatched_and_ambiguous_match_go_to_review(tmp_path):
    conn, sig = _env(tmp_path)
    mism = EX.build_legs(conn, _trade([_deal(11, "DEAL_ENTRY_IN", "buy", 2651.0, 0.1, 5, pos=5)], "mt:5"), "XAUUSD", "demo", SPEC)
    assert mism[0]["match_quality"] == "unmatched" and "account mismatch" in mism[0]["match_note"]
    none = EX.build_legs(conn, _trade([_deal(12, "DEAL_ENTRY_IN", "sell", 2651.0, 0.1, 5, pos=6)], "mt:6"), "XAUUSD", "live", SPEC)
    assert none[0]["match_quality"] == "unmatched" and none[0]["expected_price"] is None
    # a second, different idea that also fits -> review, never a guess
    from src.governance import ledger as L
    other = L.upsert_signal(conn, "other-idea", {**{k: sig[k] for k in ("scope", "code", "timeframe", "direction", "entry_type",
                                                                         "entry", "tp1", "account_mode")}, "stop": 2620.0},
                            3600, SB.NOW, atr=8.0)
    conn.execute("INSERT INTO gov_decisions (decision_id, signal_id, code, status, evaluated_at, reasons_json, policy_version, "
                 "engine_version) SELECT 'd-other', ?, code, 'WATCH', evaluated_at, reasons_json, policy_version, engine_version "
                 "FROM gov_decisions LIMIT 1", (other["signal_id"],))
    rev = EX.build_legs(conn, _trade([_deal(13, "DEAL_ENTRY_IN", "buy", 2651.0, 0.1, 5, pos=7)], "mt:7"), "XAUUSD", "live", SPEC)
    assert rev[0]["match_quality"] == "review" and rev[0]["intent_id"] is None


def test_reversal_deal_is_always_review(tmp_path):
    conn, _ = _env(tmp_path)
    legs = EX.build_legs(conn, _trade([_deal(21, "DEAL_ENTRY_IN", "buy", 2651.0, 0.1, 5, pos=9),
                                       _deal(22, "DEAL_ENTRY_INOUT", "sell", 2655.0, 0.2, 30, pos=9)], "mt:9"),
                         "XAUUSD", "live", SPEC)
    assert legs[1]["leg_kind"] == "reversal" and legs[1]["match_quality"] == "review"


# ---------------------------------------------------------------- report, investigations, calibration (Q3.8, Q3.9)
def _many(conn, n, extra=1.0):
    for i in range(n):
        EX.build_legs(conn, _trade([_deal(5000 + 2 * i, "DEAL_ENTRY_IN", "buy", 2651.0, 0.1, 5, pos=100 + i),
                                    _deal(5001 + 2 * i, "DEAL_ENTRY_OUT", "sell", 2640.0 - extra * (i % 5) / 4, 0.1, 60,
                                          reason=4, pos=100 + i)], f"mt:{100 + i}"), "XAUUSD", "live", SPEC)


def test_report_support_warnings_then_investigation_then_versioned_recalibration(tmp_path):
    conn, _ = _env(tmp_path)
    _many(conn, 6)
    rep = EX.report(conn, now=SB.NOW + timedelta(days=1))
    seg = [s for s in rep["segments"] if "|exit|" in s["segment"]][0]
    assert seg["p90_r"] is None and seg["p90_r_low_support"] is not None and "p90 needs 20" in seg["warnings"][0]
    assert seg["matched_share"] == 1.0 and seg["assumed_r"] == pytest.approx(0.05 * 8 / 10)
    assert EX.investigate(conn, rep) == []                                                # too little support
    _many(conn, 30)
    rep = EX.report(conn, now=SB.NOW + timedelta(days=1))
    seg = [s for s in rep["segments"] if "|exit|" in s["segment"]][0]
    assert seg["measured"] >= 20 and seg["p90_r"] > seg["assumed_r"]
    opened = EX.investigate(conn, rep)
    # entries paid 0.06R vs a 0.01R allowance, stop exits slipped past 0.04R: both segments are material
    assert len(opened) == 2 and EX.investigate(conn, rep) == []                          # one per segment and version
    inv_exit = [i for i in EX.investigations(conn, open_only=True) if i["segment"] == seg["segment"]][0]["inv_id"]
    ver = EX.recalibrate(conn, seg["segment"], seg["p90_r"], "kora", "observed stop slippage on XAUUSD exits")
    with pytest.raises(PermissionError):
        EX.recalibrate(conn, seg["segment"], 0.01, "kora", "trying to loosen the cost assumption")
    rep2 = EX.report(conn, now=SB.NOW + timedelta(days=1))
    seg2 = [s for s in rep2["segments"] if s["segment"] == seg["segment"]][0]
    assert seg2["assumed_r"] == seg["assumed_r"] and seg2["recalibrated_r"] == seg["p90_r"]   # original kept beside it
    assert seg2["calibration_version"] == ver
    EX.close_investigation(conn, inv_exit, "user", "recalibrated: cal version recorded")
    assert [i["segment"] for i in EX.investigations(conn, open_only=True)] != [seg["segment"]]
    assert len(EX.investigations(conn, open_only=True)) == 1


def test_empty_report_says_why():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    rep = EX.report(conn)
    assert rep["legs"] == 0 and "No broker deals recorded yet" in rep["empty_reason"] and rep["fixture"] is False


# ---------------------------------------------------------------- simulator bounds and realism (S3.02, S3.03)
def _bar(h, o, hi, lo, c):
    return {"time": f"2026-01-01T{h:02d}:00:00+00:00", "open": o, "high": hi, "low": lo, "close": c}


KNOWN = "2026-01-01T00:00:00+00:00"


def test_ambiguous_bar_reports_both_bounds():
    it = E.Intent("long", "market", 100.0, 99.0, 102.0, KNOWN)
    bars = [_bar(1, 100, 100.2, 99.8, 100), _bar(2, 100, 103, 98.5, 100)]
    b = E.bounds(bars, it, E.Costs(spread=0.0, slip=0.0))
    assert b["ambiguous"] and b["conservative"].exit_reason == "stop" and b["alternative"].exit_reason == "target"
    assert b["conservative"].net_r == pytest.approx(-1.0) and b["alternative"].net_r == pytest.approx(2.0)
    assert b["width_r"] == pytest.approx(3.0)
    clean = E.bounds([_bar(1, 100, 100.2, 99.8, 100), _bar(2, 100, 103, 99.5, 102)], it, E.Costs(spread=0.0, slip=0.0))
    assert not clean["ambiguous"] and clean["width_r"] == 0.0
    from src.governance import forward as FW
    o = FW.resolve(bars, {"direction": "long", "entry_type": "market", "entry": 100.0, "stop": 99.0, "tp1": 102.0,
                          "known_at": KNOWN, "created_at": KNOWN, "spread_at_signal": 0.0, "atr_at_signal": 1.0})
    assert o["ambiguous"] and o["net_r"] < 0 < o["net_r_alt"] and o["outcome"]["net_r_alt"] == o["net_r_alt"]


def test_gap_through_stop_is_measured_not_assumed():
    it = E.Intent("long", "market", 100.0, 99.0, 102.0, KNOWN)
    o = E.simulate([_bar(1, 100, 100.2, 99.9, 100), _bar(2, 98.0, 98.5, 97.5, 98)], it, E.Costs(spread=0.0, slip=0.0))
    assert o.exit_reason == "stop_gap" and o.exit_price == pytest.approx(98.0) and o.net_r == pytest.approx(-2.0)


def test_scale_out_and_overshoot_are_modelled():
    bars = [_bar(1, 100, 100.2, 99.9, 100), _bar(2, 100, 102.2, 100, 102), _bar(3, 102, 102.1, 99.9, 100)]
    it = E.Intent("long", "market", 100.0, 99.0, 102.0, KNOWN, scale_frac=0.5, tp2=104.0)
    o = E.simulate(bars, it, E.Costs(spread=0.0, slip=0.0))
    assert o.banked_r == pytest.approx(1.0) and o.exit_reason == "stop_breakeven" and o.net_r == pytest.approx(1.0)
    ov = E.simulate([_bar(1, 100, 100.2, 99.9, 100), _bar(2, 100, 100.1, 98.0, 98.5)],
                    E.Intent("long", "market", 100.0, 99.0, 102.0, KNOWN, overshoot_frac=0.5), E.Costs(spread=0.0, slip=0.0))
    assert ov.exit_price == pytest.approx(98.5)                                            # half the overshoot past the stop


# ---------------------------------------------------------------- the practice paper account is labelled (S3.01)
def test_quote_sampled_paper_is_practice_not_evidence(tmp_path):
    from src.analyst import paper
    from src.store.db import get_connection
    conn = get_connection(tmp_path / "pp.db")
    assert paper.BASIS == "practice" and all(s["basis"] == "practice" for s in paper.policy_stats(conn))
    from src.backtest import engine as BE
    assert "not P1 evidence" in BE.ENGINE_LABEL


def test_data_health_page_shows_execution_section(tmp_path, monkeypatch):
    conn, _ = _env(tmp_path)
    from src.dashboard import app as A
    monkeypatch.setattr(A, "_conn", lambda: conn)
    c = A.app.test_client()
    html = c.get("/data").get_data(as_text=True)
    assert "Execution quality" in html and "No broker deals recorded yet" in html
    _many(conn, 3)
    html = c.get("/data").get_data(as_text=True)
    assert "XAUUSD · exit · live" in html and "low support" in html
