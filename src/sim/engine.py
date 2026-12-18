"""Kora's shared execution simulator (K02).

Strategies emit *intents* (direction, entry type, entry, stop, target, limits on
time). This module alone decides whether and where they would have filled, and
what they would have earned net of costs. Every result carries ENGINE_VERSION so
evidence from different engines is never silently mixed.

Contract (version sim-1.0) - OHLC approximation, documented and conservative:

* Bars are treated as MID prices. A long buys at the ask (mid + spread/2) and
  sells at the bid (mid - spread/2); a short the other way round. So a long stop
  triggers when the bid touches it (low - spread/2 <= stop) and a long target
  when the bid reaches it (high - spread/2 >= tp).
* An intent is known only when its signal bar has CLOSED. Nothing fills on that
  bar. The first executable bar is the first bar whose open time is after
  `known_at`.
* Market entries fill at the open of the first executable bar (ask for long,
  bid for short) - not at the planned price. If that open is already through
  the stop, the trade is stopped at the open (exit_reason 'gap_through_stop').
* Limit entries fill only if price trades through the level within
  `fill_bars`, at the limit price (never better). Otherwise 'unfilled' - kept as
  an explicit state, never counted as a win or a loss.
* Stops are market orders once touched: if the bar opens beyond the stop the
  fill is the open (gap), otherwise the stop; then `slip` more against you.
* Same bar touches stop and target: the stop is assumed first and the outcome
  is flagged `ambiguous`. On a limit's fill bar the target cannot count (we
  can't know it printed after the fill); the stop can.
* After `max_hold` bars the trade is closed at that bar's close (bid/ask) -
  'timeout'.
* R is always measured against the INITIAL PLANNED risk |entry - stop| of the
  intent, never a moved stop or the actual fill. gross_r ignores spread and
  slippage; net_r includes them; cost_r = gross_r - net_r (charged once).
* MFE/MAE are in planned-R, from the fill to the exit, on the executable side.

What this cannot know (stated, not hidden): intrabar order of events, real
queue position for limits, real slippage distributions, swaps/financing and
commissions (0 unless passed), and historical spreads where none were archived.
Those are covered by cost SCENARIOS rather than a single surcharge.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

ENGINE_VERSION = "sim-1.0"

# Cost scenarios: multipliers on the observed/typical spread and the stop slippage
# in ATR. 'conservative' is the default evidence basis; 'severe' is the stress test.
SCENARIOS = {
    "observed": {"spread_x": 1.0, "slip_atr": 0.0},
    "conservative": {"spread_x": 1.5, "slip_atr": 0.05},
    "severe": {"spread_x": 3.0, "slip_atr": 0.25},
}

FINAL = ("won", "lost", "timeout", "unfilled")


@dataclass
class Intent:
    direction: str                 # long | short
    entry_type: str                # market | limit
    entry: float
    stop: float
    tp: float
    known_at: str                  # ISO time the signal became known (its bar's close, or when it was logged)
    fill_bars: int = 6             # limit: bars allowed to fill
    max_hold: int = 48             # bars after the fill


@dataclass
class Costs:
    spread: float | None = 0.0     # full bid-ask in price units; None = unknown (outcome flagged)
    slip: float = 0.0              # extra adverse price on stop fills
    commission: float = 0.0        # round-trip, price units
    scenario: str = "custom"


@dataclass
class Outcome:
    status: str                    # pending | open | unfilled | won | lost | timeout | invalid
    engine_version: str = ENGINE_VERSION
    scenario: str = "custom"
    fill_time: str | None = None
    fill_price: float | None = None
    exit_time: str | None = None
    exit_price: float | None = None
    exit_reason: str | None = None
    gross_r: float | None = None
    net_r: float | None = None
    cost_r: float | None = None
    mfe_r: float | None = None
    mae_r: float | None = None
    bars_held: int = 0
    ambiguous: bool = False
    cost_known: bool = True
    notes: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def final(self) -> bool:
        return self.status in FINAL


def costs_for(scenario: str, spread: float | None, atr: float | None) -> Costs:
    sc = SCENARIOS[scenario]
    return Costs(spread=None if spread is None else spread * sc["spread_x"],
                 slip=(atr or 0.0) * sc["slip_atr"], scenario=scenario)


def simulate(bars: list[dict], it: Intent, cost: Costs) -> Outcome:
    sign = 1 if it.direction == "long" else -1
    risk = abs(it.entry - it.stop)
    out = Outcome(status="pending", scenario=cost.scenario, cost_known=cost.spread is not None)
    if risk <= 0 or sign * (it.tp - it.entry) <= 0 or sign * (it.entry - it.stop) <= 0:
        out.status, out.notes = "invalid", ["stop/target on the wrong side of the entry, or zero risk"]
        return out
    half = (cost.spread or 0.0) / 2.0
    after = [b for b in bars if b["time"] > it.known_at]
    if not after:
        return out

    def buy_px(mid):    # price you pay to open a long / close a short
        return mid + half

    def sell_px(mid):
        return mid - half

    open_px = buy_px if sign > 0 else sell_px       # executable price to enter
    close_px = sell_px if sign > 0 else buy_px      # executable price to exit

    # ---- entry
    fi = None
    if it.entry_type == "market":
        b0 = after[0]
        if sign * (b0["open"] - it.stop) <= 0:
            # Price gapped through the stop before the first executable bar. Conservative: assume the
            # entry happened at the planned price when the signal fired and the stop filled at the gap.
            fi, fill_mid = 0, it.entry
            fill = open_px(fill_mid)
            out.fill_time, out.fill_price = b0["time"], round(fill, 10)
            return _finish(out, after, 0, 0, sign, risk, fill, fill_mid, b0["open"],
                           close_px(b0["open"]) - sign * cost.slip, "gap_through_stop", cost)
        if sign * (b0["open"] - it.tp) >= 0:
            out.status, out.exit_reason = "unfilled", "opened_beyond_target"
            out.notes.append("price was already past the target at the first executable open: no entry")
            return out
        fi, fill_mid = 0, b0["open"]
        fill = open_px(fill_mid)
    else:
        for j, b in enumerate(after[: it.fill_bars]):
            touch = (b["low"] + half <= it.entry) if sign > 0 else (b["high"] - half >= it.entry)
            if touch:
                fi, fill, fill_mid = j, it.entry, it.entry - sign * half
                break
        if fi is None:
            if len(after) >= it.fill_bars:
                out.status, out.exit_reason = "unfilled", "limit_not_filled"
            return out
    out.fill_time, out.fill_price, out.status = after[fi]["time"], round(fill, 10), "open"

    best = worst = 0.0
    for j in range(fi, min(len(after), fi + 1 + it.max_hold)):
        b = after[j]
        fav = close_px(b["high"] if sign > 0 else b["low"])      # executable extremes on the exit side
        adv = close_px(b["low"] if sign > 0 else b["high"])
        o = close_px(b["open"])
        best = max(best, sign * (fav - fill) / risk)
        worst = min(worst, sign * (adv - fill) / risk)
        out.mfe_r, out.mae_r = round(best, 4), round(worst, 4)
        on_limit_fill_bar = j == fi and it.entry_type == "limit"
        hit_stop = sign * (adv - it.stop) <= 0
        hit_tp = sign * (fav - it.tp) >= 0 and not on_limit_fill_bar
        if hit_stop:
            out.ambiguous = bool(hit_tp)
            gap = sign * (o - it.stop) <= 0 and not on_limit_fill_bar
            level = o if gap else it.stop
            return _finish(out, after, j, fi, sign, risk, fill, fill_mid, level + sign * half,
                           level - sign * cost.slip, "stop_gap" if gap else "stop", cost)
        if hit_tp:
            return _finish(out, after, j, fi, sign, risk, fill, fill_mid, it.tp + sign * half, it.tp, "target", cost)
        if j - fi >= it.max_hold:
            return _finish(out, after, j, fi, sign, risk, fill, fill_mid, b["close"], close_px(b["close"]), "timeout", cost)
    return out        # still open: wait for more bars


def _finish(out: Outcome, after, j, fi, sign, risk, fill, fill_mid, mid_exit, px_exit, reason, cost: Costs) -> Outcome:
    out.exit_time, out.exit_reason, out.bars_held = after[j]["time"], reason, j - fi
    out.exit_price = round(px_exit, 10)
    out.gross_r = round(sign * (mid_exit - fill_mid) / risk, 4)
    out.net_r = round(sign * (px_exit - fill) / risk - cost.commission / risk, 4)
    out.cost_r = round(out.gross_r - out.net_r, 4)
    if out.mfe_r is None:
        out.mfe_r, out.mae_r = max(0.0, out.net_r), min(0.0, out.net_r)
    out.status = "timeout" if reason == "timeout" else ("won" if out.net_r > 0 else "lost")
    return out


def run(bars: list[dict], it: Intent, cost: Costs) -> Outcome:
    return simulate(bars, it, cost)


def scenarios(bars: list[dict], it: Intent, spread: float | None, atr: float | None) -> dict[str, Outcome]:
    return {name: run(bars, it, costs_for(name, spread, atr)) for name in SCENARIOS}
