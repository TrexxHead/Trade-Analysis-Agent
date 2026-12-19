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
    scale_frac: float = 0.0        # >0: bank this fraction at the target, move the stop to entry, let the rest run
    tp2: float | None = None       # target for the remainder after a scale-out (None = managed / timeout only)
    overshoot_frac: float = 0.0    # extra adverse fill on a touched stop, as a fraction of how far the bar went past
                                   # it (spike markets, e.g. a Crash spike through a long's stop); off once trailing
    cancel_through: float | None = None   # limit: cancel if a bar CLOSES beyond this level before the fill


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
    exit_index: int | None = None  # position of the exit bar among the executable bars (after known_at)
    fill_index: int | None = None
    banked_r: float = 0.0          # R already banked by a scale-out (included in gross/net)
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


def simulate(bars: list[dict], it: Intent, cost: Costs, manager=None, tie: str = "stop") -> Outcome:
    """Fill and manage one intent. `manager(k, bar, state)` (optional) is called after each bar that didn't exit,
    with k = index among the executable bars and state = {"stop", "trailing", "fill", "risk", "sign", "entry"}.
    It may return {"stop": level} (only ever tightened: the engine refuses to loosen a stop) and/or
    {"exit": reason} to close at that bar's close. Strategy exit logic lives in the manager; fills, costs,
    gaps and ambiguity stay here, identical for every consumer.
    `tie` decides a bar that touched BOTH the stop and the target: "stop" (default, conservative, the evidence basis)
    or "target" (the alternative bound, reported beside it, never used as evidence)."""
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
            fill_mid = it.entry
            fill = open_px(fill_mid)
            out.fill_time, out.fill_price, out.fill_index = b0["time"], round(fill, 10), 0
            acc = _Acc()
            acc.close(1.0, sign, risk, fill, fill_mid, b0["open"], close_px(b0["open"]) - sign * cost.slip)
            return _finish(out, after, 0, 0, acc, "gap_through_stop", cost, risk)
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
            if sign * (close_px(b["high"] if sign > 0 else b["low"]) - it.tp) >= 0:
                out.status, out.exit_reason = "unfilled", "ran_to_target_without_fill"
                return out
            if it.cancel_through is not None and sign * (b["close"] - it.cancel_through) < 0:
                out.status, out.exit_reason = "unfilled", "cancelled"
                return out
        if fi is None:
            if len(after) >= it.fill_bars:
                out.status, out.exit_reason = "unfilled", "limit_not_filled"
            return out
    out.fill_time, out.fill_price, out.fill_index, out.status = after[fi]["time"], round(fill, 10), fi, "open"

    acc = _Acc()
    stop, tp, trailing = it.stop, it.tp, False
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
        hit_stop = sign * (adv - stop) <= 0
        hit_tp = tp is not None and sign * (fav - tp) >= 0 and not on_limit_fill_bar
        if hit_stop and hit_tp:
            out.ambiguous = True
            if tie == "target":
                hit_stop = False
        if hit_stop:
            gap = sign * (o - stop) <= 0 and not on_limit_fill_bar
            level = o if gap else stop
            if not gap and it.overshoot_frac and not trailing:
                level = stop - sign * abs(adv - stop) * it.overshoot_frac
            acc.close(acc.rem, sign, risk, fill, fill_mid, level + sign * half, level - sign * cost.slip)
            why = "stop_gap" if gap else ("stop_breakeven" if trailing and abs(stop - it.entry) < 1e-12 else
                                          ("stop_trailed" if trailing else "stop"))
            return _finish(out, after, j, fi, acc, why, cost, risk)
        if hit_tp:
            if it.scale_frac and acc.rem == 1.0:
                acc.close(it.scale_frac, sign, risk, fill, fill_mid, tp + sign * half, tp)
                out.banked_r = round(acc.net, 4)
                stop, tp, trailing = it.entry, it.tp2, True
                continue
            acc.close(acc.rem, sign, risk, fill, fill_mid, tp + sign * half, tp)
            return _finish(out, after, j, fi, acc, "target", cost, risk)
        if manager is not None:
            m = manager(j, b, {"stop": stop, "trailing": trailing, "fill": fill, "risk": risk, "sign": sign,
                               "entry": it.entry}) or {}
            if m.get("stop") is not None and sign * (m["stop"] - stop) > 0:     # tighten only
                stop, trailing = m["stop"], True
            if m.get("exit"):
                acc.close(acc.rem, sign, risk, fill, fill_mid, b["close"], close_px(b["close"]))
                return _finish(out, after, j, fi, acc, m["exit"], cost, risk)
        if j - fi >= it.max_hold:
            acc.close(acc.rem, sign, risk, fill, fill_mid, b["close"], close_px(b["close"]))
            return _finish(out, after, j, fi, acc, "timeout", cost, risk)
    return out        # still open: wait for more bars


class _Acc:
    """Accumulates gross and net R across partial exits (fractions of the position)."""

    def __init__(self):
        self.rem, self.gross, self.net, self.last_px = 1.0, 0.0, 0.0, None

    def close(self, frac, sign, risk, fill, fill_mid, mid_exit, px_exit):
        frac = min(frac, self.rem)
        self.gross += frac * sign * (mid_exit - fill_mid) / risk
        self.net += frac * sign * (px_exit - fill) / risk
        self.rem = round(self.rem - frac, 10)
        self.last_px = px_exit


def _finish(out: Outcome, after, j, fi, acc: _Acc, reason, cost: Costs, risk: float) -> Outcome:
    out.exit_time, out.exit_reason, out.bars_held, out.exit_index = after[j]["time"], reason, j - fi, j
    out.exit_price = round(acc.last_px, 10) if acc.last_px is not None else None
    out.gross_r = round(acc.gross, 4)
    out.net_r = round(acc.net - cost.commission / risk, 4)
    out.cost_r = round(out.gross_r - out.net_r, 4)
    if out.mfe_r is None:
        out.mfe_r, out.mae_r = max(0.0, out.net_r), min(0.0, out.net_r)
    out.status = "timeout" if reason == "timeout" else ("won" if out.net_r > 0 else "lost")
    return out


def run(bars: list[dict], it: Intent, cost: Costs, manager=None) -> Outcome:
    return simulate(bars, it, cost, manager)


def bounds(bars: list[dict], it: Intent, cost: Costs, manager=None) -> dict:
    """S3.02: the intrabar order is unknowable from OHLC. Return the conservative result (stop first) and the
    alternative (target first) so ambiguous trades show a range instead of one falsely precise number."""
    cons = simulate(bars, it, cost, manager, tie="stop")
    if not cons.ambiguous:
        return {"conservative": cons, "alternative": cons, "ambiguous": False, "width_r": 0.0}
    alt = simulate(bars, it, cost, manager, tie="target")
    w = (alt.net_r - cons.net_r) if alt.net_r is not None and cons.net_r is not None else None
    return {"conservative": cons, "alternative": alt, "ambiguous": True, "width_r": w}


def scenarios(bars: list[dict], it: Intent, spread: float | None, atr: float | None) -> dict[str, Outcome]:
    return {name: run(bars, it, costs_for(name, spread, atr)) for name in SCENARIOS}
