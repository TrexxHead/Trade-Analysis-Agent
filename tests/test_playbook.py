"""Playbook: live / training / off, proposals and promotion suggestions."""
from src.analyst import playbook as PB
from src.store.db import get_connection, kv_set, record_plan, resolve_plan_row, list_plans


def _plans(conn, code, setup, rs):
    for i, r in enumerate(rs):
        record_plan(conn, f"{setup}:{code}:{i}", code, {"setup": setup, "setup_name": setup, "direction": "long", "grade": "A",
                                                        "confidence": 70, "entry_type": "limit", "entry": 1, "stop": 0.9, "tp1": 1.2, "tp2": 1.3, "rr1": 2},
                    2, None)
    for p, r in zip(sorted((p for p in list_plans(conn, code, 5000) if p["setup"] == setup), key=lambda p: p["id"]), rs):
        resolve_plan_row(conn, p["id"], "won" if r > 0 else "lost", r)


def test_proposal_never_makes_anything_live(tmp_path):
    conn = get_connection(tmp_path / "p.db")
    kv_set(conn, "research", {"instruments": {"XAGUSD": {"rows": [
        {"preset": "bb_reversion@intraday", "name": "BB fade", "status": "tested", "promoted": True, "confidence": 87, "oos_stats": {"n": 40, "expectancy": 0.2}},
        {"preset": "ema_trend@swing", "name": "EMA trend", "status": "tested", "promoted": False, "oos_stats": {"n": 30, "expectancy": 0.05}}]}}})
    assert PB.status(conn, "res:bb_reversion@intraday", "XAGUSD") == "training"   # policy P1: research pass != live
    assert PB.status(conn, "res:ema_trend@swing", "XAGUSD") == "training"
    assert PB.status(conn, "breakout_retest", "V75") == "training"
    PB.set_status(conn, "breakout_retest", "V75", "live")
    assert PB.is_live(conn, {"setup": "breakout_retest"}, "V75")
    assert PB.is_live(conn, {"source": "mine", "strategy_id": "x", "setup": "my:x:long"}, "V75") is False


def test_promotion_and_demotion_suggestions(tmp_path, monkeypatch):
    conn = get_connection(tmp_path / "p.db")
    monkeypatch.setattr(PB, "entries", lambda c: [
        {"setup": "trend_pullback", "code": "XAUUSD", "name": "Trend pullback", "status": "training", "forward": PB.forward(c, "trend_pullback", "XAUUSD")},
        {"setup": "range_reversion", "code": "XAUUSD", "name": "Range reversion", "status": "live", "forward": PB.forward(c, "range_reversion", "XAUUSD")}])
    _plans(conn, "XAUUSD", "trend_pullback", [2.0, -1.0] * 15 + [2.0])        # 31 results, +0.55R avg
    _plans(conn, "XAUUSD", "range_reversion", [1.0] * 4 + [-1.0] * 6)          # 6 losses in a row
    sug = {s["setup"]: s["to"] for s in PB.suggestions(conn)}
    # S4.11/S4.13: 31 results at +0.55R no longer suggests Live (count-based promotion is rejected); demotion stays
    assert sug == {"range_reversion": "training"}
