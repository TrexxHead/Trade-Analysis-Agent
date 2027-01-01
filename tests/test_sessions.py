"""Learned trading hours: a closed market reads "Market closed", never "Data unavailable".

Shapes come from Deriv's real feed (checked Dec 2026): OTC indices trade about 06:00-22:00 UTC on weekdays, the USD
basket trades 24/5, synthetics 24/7.
"""
from datetime import datetime, timedelta, timezone

from src.governance import policy as P
from src.governance.decision import decide
from src.ingest import sessions as SS
from src.store.db import get_connection, kv_get

NOW = datetime(2026, 12, 17, 3, 30, tzinfo=timezone.utc)       # a Thursday, 03:30 UTC: US indices closed


def _bars(hours, days=42, weekdays=range(5), end=NOW):
    out, t = [], (end - timedelta(days=days)).replace(minute=0, second=0, microsecond=0)
    while t < end - timedelta(hours=1):
        if t.weekday() in weekdays and t.hour in hours:
            out.append({"time": t.isoformat(), "open": 1, "high": 1, "low": 1, "close": 1})
        t += timedelta(hours=1)
    return out


def test_learns_a_nightly_close_and_when_it_reopens():
    h = SS.learn(_bars(range(6, 22)), NOW)
    assert h and h["weeks"] >= 5
    assert not SS.is_open(h, NOW)                                         # 03:30 Thursday
    assert SS.is_open(h, NOW.replace(hour=14))
    assert SS.next_open(h, NOW) == NOW.replace(hour=6, minute=0)
    assert SS.summary(h) == "Mon–Fri, closed 22:00–06:00 UTC each day"


def test_weekend_and_24_7_shapes_and_short_history():
    fx = SS.learn(_bars(range(24)), NOW)
    sat = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
    assert SS.is_open(fx, NOW) and not SS.is_open(fx, sat)
    syn = SS.learn(_bars(range(24), weekdays=range(7)), NOW)
    assert SS.summary(syn) == "24/7" and SS.is_open(syn, sat)
    assert SS.learn(_bars(range(24), days=10), NOW) is None             # under 3 weeks: fall back to the class rule
    assert SS.market_open("EURUSD", "Forex", sat, {}) is False           # class rule: FX shut on Saturday
    assert SS.market_open("V75", "Synthetics", sat, {}) is True


def test_a_stray_bar_does_not_open_a_closed_hour():
    bars = _bars(range(6, 22)) + [{"time": (NOW - timedelta(days=8)).replace(hour=3, minute=0).isoformat()}]
    assert not SS.is_open(SS.learn(bars, NOW), NOW)


def _inp(**kw):
    base = {"now": NOW, "code": "US30", "kind": "Indices", "gov": {}, "source": "deriv", "interval_s": 900,
            "quote": {"updated_at": (NOW - timedelta(hours=6)).isoformat(), "price": 1},
            "bar_time": (NOW - timedelta(hours=7)).isoformat(), "tf_minutes": 60}
    return {**base, **kw}


def test_closed_market_is_market_closed_not_data_unavailable():
    d = decide(_inp(market_open=False, reopens="Thu 06:00 UTC"))
    codes = [r["code"] for r in d["reasons"]]
    assert codes == ["MARKET_CLOSED"] and d["status"] == P.NOT_ELIGIBLE and not d["actionable"]
    assert "reopens Thu 06:00 UTC" in d["reasons"][0]["message"]
    # the same stale data while the market should be open is a real data fault
    d2 = decide(_inp(market_open=True))
    assert d2["status"] == P.DATA_UNAVAILABLE and {"DATA_STALE_QUOTE", "DATA_STALE_BARS"} <= {r["code"] for r in d2["reasons"]}


def test_missing_symbol_says_what_the_feed_said():
    d = decide(_inp(market_open=True, quote=None, feed_error="symbol 'Wall Street 30' not found"))
    msg = next(r["message"] for r in d["reasons"] if r["code"] == "DATA_NO_QUOTE")
    assert "not found" in msg and d["status"] == P.DATA_UNAVAILABLE


def test_kill_switch_still_applies_when_closed():
    d = decide(_inp(market_open=False, gov={"kill_switch": True}))
    assert {"KILL_SWITCH", "MARKET_CLOSED"} <= {r["code"] for r in d["reasons"]}


def test_refresh_learns_from_the_candle_store(tmp_path):
    from src.store import candles as CS
    path = tmp_path / "c.db"
    CS.save("deriv", "US30", "H1", _bars(range(6, 22)), path=path)
    conn = get_connection(tmp_path / "t.db")
    SS.refresh(conn, ["US30", "XAUUSD"], ["mt5", "deriv"], now=NOW, path=path)
    hours = kv_get(conn, SS.KEY)
    assert hours["US30"]["src"] == "deriv" and "XAUUSD" not in hours
    assert SS.market_open("US30", "Indices", NOW, hours) is False and SS.reopens("US30", NOW, hours) == "Thu 06:00 UTC"


def test_nightly_closure_is_not_a_candle_gap():
    from src.ingest import quality as Q
    bars = [dict(b, open=1, high=2, low=0.5, close=1.5) for b in _bars(range(6, 22))]
    h = SS.learn(bars, NOW)
    assert Q.check(bars, "H1", "Indices", now=NOW)["gaps"] > 0                  # without hours: looks broken
    rep = Q.check(bars, "H1", "Indices", now=NOW, hours=h)
    assert rep["gaps"] == 0 and rep["expected_breaks"] > 0 and rep["grade"] == "good"


def test_data_page_shows_markets_now(tmp_path, monkeypatch):
    import src.dashboard.app as A
    from src.store.db import kv_set
    conn = get_connection(tmp_path / "t.db")
    kv_set(conn, SS.KEY, {"US30": SS.learn(_bars(range(6, 22)), datetime.now(timezone.utc))})
    kv_set(conn, "heartbeat", {"ts": datetime.now(timezone.utc).isoformat(), "source": "mt5", "errors": {"GER40": "symbol 'Germany 40' not found"}})
    monkeypatch.setattr(A, "_conn", lambda: get_connection(tmp_path / "t.db"))
    monkeypatch.setattr(A, "DASHBOARD_PASSWORD", None)
    html = A.app.test_client().get("/data").get_data(as_text=True)
    assert "Markets right now" in html and "closed 22:00–06:00 UTC each day" in html and "Germany 40" in html
