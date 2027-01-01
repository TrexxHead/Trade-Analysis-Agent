"""Kaizen engine: habits from trades, daily focus, streaks, brief layout."""
from datetime import date, datetime, timedelta, timezone

from src.analyst import growth, style
from src.store.db import get_connection, kv_get


def _t(i, open_dt, mins, pnl, sym="XAUUSD", vol=0.01, direction="buy", emotion=None):
    o = open_dt
    return {"id": f"mt5:{i}", "symbol": sym, "direction": direction, "volume": vol, "pnl": pnl, "emotion": emotion, "notes": None,
            "open_time": o.isoformat(), "close_time": (o + timedelta(minutes=mins)).isoformat()}


def _history():
    """Wins in the NY open with patience; fast re-entries after losses in Asia that lose."""
    base = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=20)
    out, i = [], 0
    for day in range(18):
        d = base + timedelta(days=day)
        out.append(_t(i, d.replace(hour=13), 25, 12.0)); i += 1                     # NY open winner, short hold
        out.append(_t(i, d.replace(hour=2), 90, -10.0)); i += 1                     # Asia loser, held long
        out.append(_t(i, d.replace(hour=3, minute=40), 70, -6.0, vol=0.03)); i += 1  # 10 min after the loss, bigger size
    return out


def test_profile_finds_real_habits(tmp_path):
    conn = get_connection(tmp_path / "g.db")
    p = growth.profile(conn, _history())
    leak_ids = {l["id"] for l in p["leaks"]}
    assert {"revenge", "session_worst", "hold_losers", "upsize"} <= leak_ids
    assert any(s["id"] == "session_best" and s["session"] == "NY open" for s in p["strengths"])
    assert all(l.get("rule") for l in p["leaks"])


def test_too_few_trades_is_honest(tmp_path):
    conn = get_connection(tmp_path / "g.db")
    assert growth.profile(conn, _history()[:3])["leaks"] == []


def test_daily_focus_streak_and_progression(tmp_path):
    conn = get_connection(tmp_path / "g.db")
    trades = _history()
    d0 = datetime.now().astimezone().date()
    st = growth.daily(conn, today=d0, trades=trades)
    assert st["today"]["rule"]
    assert growth.daily(conn, today=d0, trades=trades)["today"] == st["today"]      # idempotent within a day
    focus_id = st["today"]["id"]
    # three clean trading days in a row -> the habit is "mastered" and Kora moves on
    clean = list(trades)
    for k in range(1, 4):
        day = d0 + timedelta(days=k - 1)
        noon = datetime(day.year, day.month, day.day, 13, 0, tzinfo=timezone.utc)
        clean.append(_t(1000 + k, noon, 20, 5.0))
        st = growth.daily(conn, today=d0 + timedelta(days=k), trades=clean)
    assert st["streak"] >= 3 and st["kept"] >= 3 and st["compound"] >= 3
    assert st["today"]["id"] != focus_id


def test_broken_day_resets_streak(tmp_path):
    conn = get_connection(tmp_path / "g.db")
    k = {"days": [{"date": "2026-11-28", "id": "overtrade", "rule": "Max 3", "cap": 3, "kept": True, "judged": True},
                  {"date": "2026-11-29", "id": "overtrade", "rule": "Max 3", "cap": 3, "kept": False, "judged": True},
                  {"date": "2026-11-30", "id": "overtrade", "rule": "Max 3", "cap": 3}]}
    assert growth._state(conn, k)["streak"] == 0


def test_trade_flags_and_topics():
    h = _history()
    assert any("revenge" in f for f in growth.trade_flags(h[2], h))
    assert growth.topic_of("what is a fair value gap?") == "fair value gaps"
    assert growth.topic_of("should I scalp this?") == "trade styles"


def test_interactions_logged(tmp_path):
    conn = get_connection(tmp_path / "g.db")
    growth.log_question(conn, "explain FVG", "fair value gaps")
    growth.log_question(conn, "FVG again", "fair value gaps")
    assert growth.interests(conn)[0] == ("fair value gaps", 2)
    assert kv_get(conn, "kora_interactions")["asked"] == 2


def test_style_and_two_to_one():
    c = {"timeframe": "M5", "direction": "long", "entry": 100.0, "stop": 99.0, "rr1": 1.2, "rr2": 1.4, "grade": "A", "confidence": 80,
         "sizing": {"tradable": True}}
    assert style.style_of(c) == "Scalp" and style.rr_target(c) == 102.0
    assert style.call(c).startswith("Skip")                            # 1.4R max: not worth it
    c.update(rr2=1.8)
    assert "2R target" in style.call(c) and style.call(c).startswith("Take it")
    c.update(timeframe="H4", rr2=3.0)
    assert style.style_of(c) == "Swing" and "bold play" in style.call(c, appetite="bold")
    assert style.call({**c, "sizing": {"tradable": False}}).startswith("Skip")


def test_why_no_entry_explains_strong_trend_without_setup():
    rep = {"bias": "Bearish", "confidence": 94, "candidates": [], "digits": 3,
           "signals": [{"n": "Location (H1)", "s": "Discount 35%"}, {"n": "RSI (H1)", "s": "32.5"}, {"n": "Volatility regime", "s": "Compressed"}],
           "key_levels": [{"price": 5562.997, "kind": "resistance", "tf": "H1", "distance_atr": 0.47}]}
    w = style.why_no_entry(rep)
    assert len(w) == 3 and "selling low" in w[0] and "stretched" in w[1]
    assert style.why_no_entry({**rep, "candidates": [{"x": 1}]}) == []
    assert "5,562.997" in style.why_no_entry({**rep, "signals": []})[0]
