"""Model D: the 05:00 New York 4H candle sets a zone; the next 4H close outside it decides the day."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from src.analyst import smc
from src.analyst import ta

NY = ZoneInfo("America/New_York")


def _day(prices_by_ny_hour, date=(2026, 12, 2)):
    """15M candles for one NY day from 00:00 to 23:45; price path set per NY hour (linear inside the hour)."""
    out = []
    start = datetime(*date, 0, 0, tzinfo=NY)
    for k in range(96):
        t = start + timedelta(minutes=15 * k)
        h = t.hour
        p0, p1 = prices_by_ny_hour.get(h, 2650.0), prices_by_ny_hour.get(h + 1, prices_by_ny_hour.get(h, 2650.0))
        f = (t.minute / 60)
        o = p0 + (p1 - p0) * f
        cl = p0 + (p1 - p0) * (f + 0.25)
        out.append({"time": t.astimezone(timezone.utc).isoformat(), "open": o, "high": max(o, cl) + 0.5, "low": min(o, cl) - 0.5, "close": cl})
    return out


def test_close_above_zone_means_buys_on_the_retest():
    path = {h: 2650.0 for h in range(24)}
    path.update({5: 2650, 6: 2656, 7: 2648, 8: 2652, 9: 2653, 10: 2660, 11: 2666, 12: 2668, 13: 2664, 14: 2657, 15: 2662, 16: 2672, 17: 2675})
    c = _day(path)
    p = smc.params_for({"model": "D"})
    s = smc.setups_d(c, p, ta.atr(c, 14))
    assert len(s) == 1 and s[0]["sign"] == 1
    lo, hi = s[0]["zone"]
    assert s[0]["entry"] == hi and s[0]["stop"] == lo                       # retest of the top edge, stop below the zone
    placed_ny = datetime.fromisoformat(c[s[0]["placed"]]["time"]).astimezone(NY)
    assert placed_ny.hour == 12 and placed_ny.minute == 45                  # decided on the 09:00-13:00 4H close
    r = smc.simulate(c, s[0], "target", p["max_hold"])
    assert r is not None                                                    # the 14:00 dip retests the edge and fills


def test_close_inside_then_below_means_sells():
    path = {h: 2650.0 for h in range(24)}
    path.update({5: 2650, 6: 2655, 7: 2647, 8: 2651, 9: 2652, 10: 2653, 11: 2651, 12: 2651, 13: 2649, 14: 2640, 15: 2635, 16: 2630, 17: 2628})
    c = _day(path)
    s = smc.setups_d(c, smc.params_for({"model": "D"}), ta.atr(c, 14))
    assert len(s) == 1 and s[0]["sign"] == -1
    assert datetime.fromisoformat(c[s[0]["placed"]]["time"]).astimezone(NY).hour == 16   # second 4H candle decided it


def test_wick_through_without_close_is_no_trade():
    path = {h: 2650.0 for h in range(24)}
    path.update({5: 2650, 6: 2656, 7: 2647, 8: 2651})
    c = _day(path)
    c[50]["high"] += 30                                                     # a spike through the zone that closes back inside
    assert smc.setups_d(c, smc.params_for({"model": "D"}), ta.atr(c, 14)) == []


def test_market_entry_fills_at_the_close():
    path = {h: 2650.0 for h in range(24)}
    path.update({5: 2650, 6: 2656, 7: 2648, 8: 2652, 9: 2653, 10: 2660, 11: 2666, 12: 2668, 13: 2690, 14: 2720, 15: 2760, 16: 2800, 17: 2800})
    c = _day(path)
    p = smc.params_for({"model": "D", "entry_mode": "close"})
    s = smc.setups_d(c, p, ta.atr(c, 14))[0]
    assert s["market"] and s["entry"] == c[s["placed"]]["close"]
    assert smc.simulate(c, s, "target", p["max_hold"])[1] == s["placed"]


def test_zone_status_text():
    path = {h: 2650.0 for h in range(24)}
    path.update({5: 2650, 6: 2656, 7: 2648, 8: 2652, 9: 2653, 10: 2660, 11: 2666, 12: 2668, 13: 2664, 14: 2657, 15: 2662})
    c = _day(path)
    early = smc.zone_today(c[:30], {"model": "D"})
    assert early["state"] == "forming"
    mid = smc.zone_today(c[:44], {"model": "D"})
    assert mid["state"] == "inside" and "still open" in mid["text"]
    done = smc.zone_today(c[:60], {"model": "D"})
    assert done["state"] == "bias" and done["bias"] == "long" and "BUYS today" in done["text"]
    from src.analyst import strategies as ST
    from src.analyst import strategy_fixes as F
    assert "Zone" in ST.live_state(c[:61], F.GOLD_DAILY, {"code": "XAUUSD"})["text"]


def test_jamaica_clock_differs_in_summer():
    from datetime import datetime, timezone
    p_ny, p_ja = smc.params_for({"model": "D"}), smc.params_for({"model": "D", "zone_clock": "jamaica_utc-5"})
    t = datetime(2026, 7, 1, 10, 0, tzinfo=timezone.utc)
    assert smc._clock(p_ny)(t).hour == 6 and smc._clock(p_ja)(t).hour == 5      # summer: NY is UTC-4, Jamaica UTC-5
    w = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    assert smc._clock(p_ny)(w).hour == smc._clock(p_ja)(w).hour == 5            # winter: the same
