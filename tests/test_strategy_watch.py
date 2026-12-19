"""Your strategies scanned live + the evening report."""
from datetime import datetime

from src.analyst import evening, strategy_watch as SW
from src.store.db import get_connection, kv_get, kv_set

ST = {"id": "mine1", "name": "My EMA/Stoch", "template": "ema_stoch", "instruments": ["XAUUSD"],
      "params": {"entry_tf": "M15", "htf": "none", "exit": "tp2"}}
CANDLES = [{"time": f"2026-12-02T{h:02d}:{m:02d}:00+00:00", "open": 2650 + i * 0.1, "high": 2651 + i * 0.1, "low": 2649 + i * 0.1,
            "close": 2650.5 + i * 0.1} for i, (h, m) in enumerate((h, m) for h in range(0, 24) for m in (0, 15, 30, 45))][:80]
SIG = {"direction": "long", "entry": 2658.0, "stop": 2654.0, "tp1": 2662.0, "tp2": 2666.0, "confidence": 64, "exit_rule": "TP2",
       "setup_name": "EMA cross", "rr1": 1.0, "rr2": 2.0}


def _patch(monkeypatch, sig=SIG):
    from src.analyst import strategies
    monkeypatch.setattr(strategies, "saved", lambda s: [ST])
    monkeypatch.setattr(strategies, "bars_needed", lambda st: 300)
    monkeypatch.setattr(strategies, "live_state", lambda c, st, meta=None: {"ok": True, "text": "14 EMA above 50 EMA"})
    monkeypatch.setattr(strategies, "live_candidates", lambda c, st, meta, stats: [dict(sig)] if sig else [])


def test_scan_reports_new_signal_once_with_feedback(tmp_path, monkeypatch):
    _patch(monkeypatch)
    conn = get_connection(tmp_path / "s.db")
    kv_set(conn, "strategy_bt", {"mine1": {"XAUUSD": {"grid": [{"htf": "none", "exit": "tp2", "exit_name": "TP2",
                                                              "all": {"n": 40, "expectancy": -0.12}, "long": {"n": 20, "expectancy": -0.3}}],
                                                     "best": {"htf": "none", "exit": "trail", "exit_name": "Trailing stop", "all": {"n": 40, "expectancy": 0.21}}}}})
    rep = {"code": "XAUUSD", "bias": "Bearish", "confidence": 71, "digits": 2, "candidates": [], "signals": [], "key_levels": []}
    cat = {"XAUUSD": {"code": "XAUUSD", "symbol": "XAUUSD", "digits": 2}}
    fresh = SW.scan(conn, {"XAUUSD": {"M15": CANDLES}}, {"XAUUSD": rep}, {"min_rr": 2.0}, {}, ["XAUUSD"], cat)
    assert len(fresh) == 1
    fb = " ".join(fresh[0]["signal"]["feedback"])
    assert "Against my read" in fb and "-0.12R" in fb and "trailing stop" in fb and "lost money in the backtest" in fb
    assert SW.scan(conn, {"XAUUSD": {"M15": CANDLES}}, {"XAUUSD": rep}, {}, {}, ["XAUUSD"], cat) == []   # no repeat
    assert SW.needed_timeframes({}, ["XAUUSD"]) == {"XAUUSD": {"M15": 300}}
    msg = SW.message(fresh[0])
    assert "YOUR STRATEGY · My EMA/Stoch" in msg and "Kora's take" in msg


def test_signals_are_forward_tested(tmp_path, monkeypatch):
    _patch(monkeypatch)
    conn = get_connection(tmp_path / "s.db")
    cat = {"XAUUSD": {"code": "XAUUSD", "symbol": "XAUUSD", "digits": 2}}
    SW.scan(conn, {"XAUUSD": {"M15": CANDLES}}, {}, {}, {}, ["XAUUSD"], cat)
    later = CANDLES + [{"time": "2026-12-03T00:00:00+00:00", "open": 2659, "high": 2663, "low": 2658, "close": 2662}]
    done = SW.resolve(conn, {"XAUUSD": {"M15": later}})
    assert done and done[0]["status"] == "won"
    rec = SW.record(conn, "mine1")
    assert rec["n"] == 1 and rec["won"] == 1 and rec["avg_r"] > 0


def test_evening_report_schedule_and_sections(tmp_path, monkeypatch):
    _patch(monkeypatch, None)
    conn = get_connection(tmp_path / "e.db")
    at = datetime(2026, 12, 2, 20, 5).astimezone()
    assert evening.due(conn, at) and not evening.due(conn, at.replace(hour=19))
    text = evening.build(conn, at)
    for h in ("Evening report", "WHAT I LEARNED TODAY", "HOW I GOT BETTER", "YOUR STRATEGIES", "YOU TODAY", "DASHBOARD & PLATFORM NOTES", "My EMA/Stoch"):
        assert h in text
    evening.mark_sent(conn, at)
    assert not evening.due(conn, at)
    evening.store(conn, text, at)
    assert kv_get(conn, "evening_reports")[-1]["date"] == "2026-12-02"
