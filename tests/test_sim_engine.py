"""Shared simulator contract (src/sim/engine.py): fills, costs, ambiguity, gaps, nulls."""
import random
import statistics

from src.sim.engine import ENGINE_VERSION, Costs, Intent, run, scenarios


def bar(t, o, h, l, c):
    return {"time": f"2026-01-01T{t:02d}:00:00+00:00", "open": o, "high": h, "low": l, "close": c}


KNOWN = "2026-01-01T00:00:00+00:00"   # signal known at the close of bar 0


def long_market(entry=100.0, stop=99.0, tp=102.0, **kw):
    return Intent("long", "market", entry, stop, tp, KNOWN, **kw)


def test_signal_bar_is_never_filled():
    bars = [bar(0, 100, 105, 95, 100)]          # same time as known_at: excluded
    o = run(bars, long_market(), Costs())
    assert o.status == "pending" and o.fill_time is None


def test_market_fills_next_open_and_r_uses_planned_risk():
    bars = [bar(1, 100.5, 102.6, 100.4, 102.5)]
    o = run(bars, long_market(), Costs())
    assert o.fill_price == 100.5 and o.status == "won"
    assert o.net_r == round((102 - 100.5) / 1.0, 4)     # planned risk is 1.0, not the 1.5 to the actual fill
    assert o.engine_version == ENGINE_VERSION


def test_spread_charged_on_both_sides_once():
    bars = [bar(1, 100, 103, 99.9, 102.5)]
    o = run(bars, long_market(), Costs(spread=0.2))
    assert o.fill_price == 100.1                        # buy at the ask
    # target triggers when the BID reaches 102 (mid 102.1): round trip costs the full 0.2 spread
    assert abs(o.gross_r - 2.1) < 1e-9 and abs(o.cost_r - 0.2) < 1e-9 and abs(o.net_r - 1.9) < 1e-9
    assert abs(o.gross_r - o.cost_r - o.net_r) < 1e-9   # cost counted exactly once


def test_short_mirrors_long():
    bars = [bar(1, 100, 100.1, 97, 97.5)]
    o = run(bars, Intent("short", "market", 100, 101, 98, KNOWN), Costs(spread=0.2))
    assert o.fill_price == 99.9 and o.status == "won"   # sell at the bid, buy back at the ask = target
    assert abs(o.net_r - (99.9 - 98) / 1.0) < 1e-9


def test_same_bar_stop_and_target_is_a_flagged_loss():
    bars = [bar(1, 100, 103, 98.5, 101)]
    o = run(bars, long_market(), Costs())
    assert o.status == "lost" and o.ambiguous and o.exit_reason == "stop"


def test_gap_through_stop_fills_at_the_open_plus_slip():
    bars = [bar(1, 100, 100.5, 99.5, 100), bar(2, 98.0, 98.2, 97.5, 98)]
    o = run(bars, long_market(), Costs(slip=0.1))
    assert o.exit_reason == "stop_gap" and o.exit_price == 97.9
    assert o.net_r < -1.5


def test_market_open_already_through_stop_counts_from_planned_entry():
    bars = [bar(1, 98.0, 98.5, 97.8, 98.2)]
    o = run(bars, long_market(), Costs())
    assert o.exit_reason == "gap_through_stop" and o.net_r <= -2.0 + 1e-9


def test_market_open_beyond_target_is_not_entered():
    bars = [bar(1, 103.0, 103.5, 102.8, 103.2)]
    o = run(bars, long_market(), Costs())
    assert o.status == "unfilled" and o.net_r is None


def test_limit_unfilled_is_explicit_and_pending_before_window_ends():
    it = Intent("long", "limit", 99.5, 99.0, 101.0, KNOWN, fill_bars=3)
    bars = [bar(1, 100, 100.5, 99.8, 100), bar(2, 100, 100.6, 99.7, 100)]
    assert run(bars, it, Costs()).status == "pending"
    bars.append(bar(3, 100, 100.6, 99.9, 100))
    o = run(bars, it, Costs())
    assert o.status == "unfilled" and o.net_r is None


def test_limit_target_cannot_count_on_fill_bar_but_stop_can():
    it = Intent("long", "limit", 99.5, 99.0, 101.0, KNOWN)
    o = run([bar(1, 100, 101.5, 99.4, 101)], it, Costs())
    assert o.status == "open"                                  # target printed on the fill bar: not counted
    o = run([bar(1, 100, 101.5, 98.9, 101)], it, Costs())
    assert o.status == "lost" and o.exit_reason == "stop"      # stop on the fill bar: counted


def test_limit_needs_the_ask_to_trade_through():
    it = Intent("long", "limit", 99.5, 99.0, 101.0, KNOWN, fill_bars=1)
    o = run([bar(1, 100, 100.2, 99.45, 100)], it, Costs(spread=0.2))   # mid low 99.45 -> ask 99.55: no fill
    assert o.status == "unfilled"


def test_timeout_closes_at_the_executable_close():
    it = long_market(max_hold=2)
    bars = [bar(1, 100, 100.5, 99.5, 100.2), bar(2, 100.2, 100.6, 99.6, 100.3), bar(3, 100.3, 100.7, 99.7, 100.4)]
    o = run(bars, it, Costs(spread=0.2))
    assert o.status == "timeout" and o.exit_reason == "timeout" and o.bars_held == 2
    assert abs(o.net_r - (100.3 - 100.1)) < 1e-9


def test_open_trade_waits_for_more_bars():
    o = run([bar(1, 100, 100.5, 99.5, 100.2)], long_market(), Costs())
    assert o.status == "open" and o.net_r is None and o.mfe_r is not None


def test_invalid_geometry_is_rejected():
    assert run([bar(1, 100, 101, 99, 100)], Intent("long", "market", 100, 101, 102, KNOWN), Costs()).status == "invalid"


def test_unknown_spread_is_flagged():
    o = run([bar(1, 100, 103, 99.9, 102)], long_market(), Costs(spread=None))
    assert o.cost_known is False


def test_scenarios_are_ordered_by_cost():
    bars = [bar(1, 100, 100.5, 99.5, 100), bar(2, 100, 100.2, 98.5, 99)]
    res = scenarios(bars, long_market(), spread=0.1, atr=1.0)
    assert res["observed"].net_r >= res["conservative"].net_r >= res["severe"].net_r


def _walk(seed, n=4000, start=100.0, vol=0.3):
    rnd = random.Random(seed)
    bars, px = [], start
    for i in range(n):
        o = px
        path = [o + rnd.gauss(0, vol) for _ in range(4)]
        c = path[-1]
        bars.append({"time": f"2026-01-01T00:00:00+00:00#{i:06d}", "open": o, "high": max(o, *path),
                     "low": min(o, *path), "close": c})
        px = c
    return bars


def test_deterministic():
    bars = _walk(7, 300)
    it = Intent("long", "market", bars[10]["close"], bars[10]["close"] - 1, bars[10]["close"] + 2, bars[10]["time"])
    a, b = run(bars, it, Costs(spread=0.05)), run(bars, it, Costs(spread=0.05))
    assert a.as_dict() == b.as_dict()


def test_random_walk_null_shows_no_edge_after_costs():
    """Random entries on driftless random walks: gross ~ 0, net < 0. A positive mean here would mean the
    engine itself manufactures edge (the bias the old tight-stop test exposed)."""
    gross, net = [], []
    for seed in range(12):
        bars = _walk(seed)
        rnd = random.Random(1000 + seed)
        for i in range(50, len(bars) - 60, 37):
            px, side = bars[i]["close"], rnd.choice(("long", "short"))
            s = 1 if side == "long" else -1
            risk = rnd.choice((0.3, 0.6, 1.0, 1.5))
            it = Intent(side, "market", px, px - s * risk, px + s * risk * rnd.choice((1, 2)), bars[i]["time"], max_hold=48)
            o = run(bars, it, Costs(spread=0.05, slip=0.02))
            if o.net_r is not None:
                gross.append(o.gross_r)
                net.append(o.net_r)
    assert len(net) > 1000
    se = statistics.stdev(gross) / len(gross) ** 0.5
    assert abs(statistics.mean(gross)) < 3 * se + 0.02
    assert statistics.mean(net) < 0
