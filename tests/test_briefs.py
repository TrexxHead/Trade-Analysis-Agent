"""The brief schedule (Sunday off, Saturday-night recap) and its action-first content."""
from datetime import datetime, timedelta, timezone

from src.analyst import briefing
from src.analyst import playbook as PB
from src.store.db import kora_connection, kv_get, kv_set, save_analysis

GOLD = {"tick_size": 0.01, "tick_value": 1.0, "volume_min": 0.01, "volume_step": 0.01}


ELIGIBLE = {"status": "ELIGIBLE_FOR_REVIEW", "actionable": True, "reasons": [], "blockers": []}
UNAPPROVED = {"status": "WATCH", "actionable": False, "blockers": ["SCOPE_NOT_APPROVED"],
              "reasons": [{"code": "SCOPE_NOT_APPROVED", "status": "WATCH", "message": "Not approved"}]}
TOO_BIG = {"status": "NOT_ELIGIBLE", "actionable": False, "blockers": ["SIZE_MIN_LOT_EXCEEDS_CAP"],
           "reasons": [{"code": "SIZE_MIN_LOT_EXCEEDS_CAP", "status": "NOT_ELIGIBLE", "message": "min lot"}]}


def _cand(setup, direction="long", conf=72, entry=2000.0, stop=1990.0, sizing=None, fit="full", precision=None, decision=None):
    return {"setup": setup, "setup_name": setup.replace("_", " ").title(), "direction": direction, "confidence": conf,
            "grade": "A" if conf >= 70 else "B", "rating": conf / 10, "entry_type": "limit", "entry": entry, "stop": stop,
            "tp1": entry + 2 * (entry - stop), "tp2": entry + 3 * (entry - stop), "rr1": 2.0, "rr2": 3.0, "timeframe": "H1",
            "confluence": ["Trend up on H1", "H4 agrees"], "against": ["RSI stretched"], "trigger": "H1 close back above the EMA",
            "invalidation": "H1 close below 1,990", "calibration": {"n": 40, "hit_rate": 45, "expectancy": 0.2},
            "sizing": sizing or {"lots": 0.01, "risk_usd": 10.0, "risk_pct": 1.0, "reward_usd": 20.0, "tradable": True},
            "fit": fit, **({"precision": precision} if precision else {}), **({"decision": decision} if decision else {})}


def _rep(code, cands, price=2003.0):
    return {"code": code, "digits": 2, "price": price, "bias": "Bullish", "confidence": 70, "opportunity": 60,
            "regime": {"primary": "Trending"}, "fundamentals": {}, "headline": "x", "verdict": "x", "candidates": cands,
            "key_levels": [{"price": 1995.0, "kind": "support", "tf": "H4", "distance_atr": -0.8, "touches": 3}],
            "reads": {"D1": {"direction": "up"}, "H4": {"direction": "up"}}, "atr": 10.0, "exec_tf": "H1"}


def _conn(tmp_path, watch=("XAUUSD", "V75", "BOOM1000")):
    conn = kora_connection(tmp_path / "t.db")
    kv_set(conn, "settings", {"watchlist": list(watch)})
    return conn


def test_sunday_is_a_rest_day_and_saturday_night_is_the_recap(tmp_path):
    conn = _conn(tmp_path)
    kv_set(conn, "settings", {"watchlist": ["XAUUSD"], "brief": {"enabled": True, "times": ["07:00", "13:00"]},
                              "evening": {"enabled": True, "time": "20:00"}})
    sun = datetime(2026, 12, 20, 7, 5).astimezone()          # a Sunday
    sat = datetime(2026, 12, 19, 20, 5).astimezone()
    fri = datetime(2026, 12, 18, 20, 5).astimezone()
    assert sun.weekday() == 6 and briefing.due(conn, sun) is None
    assert briefing.evening_due(conn, sun.replace(hour=20)) is None
    assert briefing.evening_due(conn, sat) == "weekly" and briefing.kind_for(sat) == "weekly"
    assert briefing.evening_due(conn, fri) == "night" and briefing.kind_for(fri) == "night"
    assert briefing.due(conn, sat.replace(hour=7)) == "07:00"   # synthetics trade on Saturday, so the day briefs still go


def test_only_eligible_decisions_reach_the_live_section(tmp_path):
    """Policy P1: the live section is exactly the candidates whose scan-time decision is ELIGIBLE FOR REVIEW.
    A 'live' playbook choice, a precision variant or an unaffordable size never puts a setup there."""
    conn = _conn(tmp_path)
    kv_set(conn, "account", {"login": 1, "equity": 100.0, "free_margin": 100.0})
    kv_set(conn, "symbol_specs", {"XAUUSD": GOLD})
    PB.set_status(conn, "liquidity_sweep", "V75", "live")          # your wish - but not approved
    PB.set_status(conn, "breakout_retest", "BOOM1000", "live")
    unfit = {"lots": 0.2, "risk_usd": 40.0, "risk_pct": 40.0, "tradable": False, "reason": "Minimum lot too big"}
    save_analysis(conn, "XAUUSD", "c1", _rep("XAUUSD", [_cand("trend_pullback", decision=ELIGIBLE)]))
    save_analysis(conn, "V75", "c1", _rep("V75", [_cand("liquidity_sweep", "short", 62, 500.0, 505.0, decision=UNAPPROVED)], 498.0))
    save_analysis(conn, "BOOM1000", "c1", _rep("BOOM1000", [_cand("breakout_retest", conf=70, entry=9000.0, stop=8990.0,
                                                                   sizing=dict(unfit), fit="unfit", decision=TOO_BIG,
                                                                   precision={"possible": False, "unlock_equity": 1333.0})], 9001.0))
    now = datetime(2026, 12, 16, 7, 5).astimezone()
    text = briefing.build(conn, now, kind="morning")
    live = text.split("⚡ ELIGIBLE FOR REVIEW")[1].split("🧪 WATCH")[0]
    demo = text.split("🧪 WATCH")[1].split("⏳ WATCH")[0] if "⏳ WATCH" in text else text.split("🧪 WATCH")[1]
    assert "not an instruction" in text
    assert "XAUUSD BUY" in live and "Valid:" in live and "Cancel if:" in live and "Evidence:" in live and "Trigger:" in live
    assert "V75" not in live and "BOOM1000" not in live
    assert "V75 SELL" in demo and "not approved" in demo
    assert "BOOM1000 BUY" in demo and "can't size it" in demo and "$1,333" not in demo and "unlock" not in text
    assert "🪜" in text                                   # the equity ladder in the header


def test_no_decision_means_not_live_even_if_your_playbook_says_live(tmp_path):
    conn = _conn(tmp_path, ("XAUUSD",))
    PB.set_status(conn, "trend_pullback", "XAUUSD", "live")
    save_analysis(conn, "XAUUSD", "c1", _rep("XAUUSD", [_cand("trend_pullback")]))      # an old analysis with no decision
    text = briefing.build(conn, datetime(2026, 12, 16, 7, 5).astimezone(), kind="morning")
    live = text.split("⚡ ELIGIBLE FOR REVIEW")[1].split("\n\n")[0]
    assert "XAUUSD BUY" not in live and "no setup is approved yet" in live


def test_night_brief_and_weekly_recap(tmp_path):
    conn = _conn(tmp_path, ("XAUUSD",))
    save_analysis(conn, "XAUUSD", "c1", _rep("XAUUSD", []))
    fri = datetime(2026, 12, 18, 20, 5).astimezone()
    night = briefing.build(conn, fri)
    assert night.startswith("🌙 KORA · Night brief") and "📊 TODAY" in night and "tonight & tomorrow" in night
    sat = datetime(2026, 12, 19, 20, 5).astimezone()
    assert briefing.build(conn, sat) and not kv_get(conn, briefing.WEEK_SNAP)   # a preview doesn't move the baseline
    week = briefing.build(conn, sat, save=True)
    assert week.startswith("📅 KORA · Weekly recap") and "THE WEEK IN NUMBERS" in week and "NEXT WEEK · the map" in week
    assert "XAUUSD:" in week and "pullback buys" in week          # D1 + H4 up -> what to look for on Sunday
    assert kv_get(conn, briefing.WEEK_SNAP)["at"]
    # changed-only sections: a second recap with nothing new doesn't repeat them
    again = briefing.build(conn, sat + timedelta(minutes=1))
    assert "STRATEGIES & PROVEN EDGES" not in again and "1% BETTER" not in again


def test_weekend_skips_closed_markets(tmp_path):
    conn = _conn(tmp_path, ("XAUUSD", "V75"))
    PB.set_status(conn, "trend_pullback", "XAUUSD", "live")
    PB.set_status(conn, "trend_pullback", "V75", "live")
    save_analysis(conn, "XAUUSD", "c1", _rep("XAUUSD", [_cand("trend_pullback", decision=ELIGIBLE)]))
    save_analysis(conn, "V75", "c1", _rep("V75", [_cand("trend_pullback", entry=500.0, stop=495.0, decision=ELIGIBLE)], 501.0))
    sat = datetime(2026, 12, 19, 9, 5, tzinfo=timezone.utc)
    text = briefing.build(conn, sat, kind="morning")
    live = text.split("⚡ ELIGIBLE FOR REVIEW")[1]
    assert "V75 BUY" in live and "XAUUSD BUY" not in live and "XAUUSD (closed)" in text
    assert "closed for the weekend" in text
