"""Checks closed trades against config/rules.yaml.

oversize_risk and daily_loss_limit_breached both need balance/risk data that
isn't available for every trade: daily_loss_limit_breached needs
balance_after (populated for MT4/5 trades via MetaApi, not yet for Deriv);
oversize_risk needs each trade's planned risk_amount, which only exists for
trades that have been annotated (src/store/db.py's trade_annotations) -
manually-placed trades won't have one until tagged. Both rules simply skip
trades missing the data they need rather than guessing.
"""
from datetime import datetime

import yaml

from src.analysis.metrics import compute_daily_progress


def load_rules(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts)


def evaluate_trades(trades: list[dict], rules: dict) -> dict[str, list[dict]]:
    flags: dict[str, list[dict]] = {t["id"]: [] for t in trades}
    if not trades:
        return flags

    behavior = rules["behavior"]
    risk_cfg = rules["risk"]
    sorted_trades = sorted(trades, key=lambda t: t["open_time"])

    for prev, cur in zip(sorted_trades, sorted_trades[1:]):
        if prev["pnl"] < 0:
            gap_minutes = (_parse(cur["open_time"]) - _parse(prev["close_time"])).total_seconds() / 60
            if 0 <= gap_minutes < behavior["min_minutes_between_trades_after_loss"]:
                flags[cur["id"]].append({
                    "rule_id": "revenge_trade",
                    "detail": f"Opened {gap_minutes:.1f} min after a loss on {prev['symbol']}",
                })

    session_exempt = set(behavior.get("session_exempt_symbols", []))
    for t in sorted_trades:
        if t["symbol"] in session_exempt:
            continue
        hour = _parse(t["open_time"]).hour
        if not any(start <= hour < end for start, end in behavior["allowed_sessions_utc"]):
            flags[t["id"]].append({"rule_id": "outside_session", "detail": f"Opened at {hour:02d}:00 UTC"})

    by_day: dict[str, list[dict]] = {}
    for t in sorted_trades:
        day = _parse(t["open_time"]).date().isoformat()
        by_day.setdefault(day, []).append(t)
    for day, day_trades in by_day.items():
        if len(day_trades) > behavior["max_trades_per_day"]:
            for idx, t in enumerate(day_trades[behavior["max_trades_per_day"]:], start=behavior["max_trades_per_day"] + 1):
                flags[t["id"]].append({
                    "rule_id": "overtrading",
                    "detail": f"Trade #{idx} of {len(day_trades)} on {day}",
                })

    events = []
    for t in sorted_trades:
        events.append((_parse(t["open_time"]), 1, t))
        events.append((_parse(t["close_time"]), -1, t))
    events.sort(key=lambda e: (e[0], e[1]))  # closes before opens at the same instant

    open_count = 0
    for _, delta, t in events:
        if delta == 1:
            open_count += 1
            if open_count > risk_cfg["max_open_positions"]:
                flags[t["id"]].append({
                    "rule_id": "too_many_open_positions",
                    "detail": f"{open_count} positions open simultaneously",
                })
        else:
            open_count -= 1

    # Review A28: adding to a position that is already losing (averaging down). Stacking onto a winner is not
    # flagged. "Losing" = the new entry is at a worse price than an earlier same-direction entry in the same
    # market that was still open at that moment. Flag only: Kora never touches the position.
    def _dir(t):
        d = str(t.get("direction") or "").lower()
        return {"long": "buy", "short": "sell"}.get(d, d)
    for t in sorted_trades:
        if t.get("open_price") is None:
            continue
        t0 = _parse(t["open_time"])
        for u in sorted_trades:
            if u is t or u.get("symbol") != t.get("symbol") or _dir(u) != _dir(t) or u.get("open_price") is None:
                continue
            if not (_parse(u["open_time"]) < t0 < _parse(u["close_time"])):
                continue
            worse = t["open_price"] < u["open_price"] if _dir(t) == "buy" else t["open_price"] > u["open_price"]
            if worse:
                flags[t["id"]].append({"rule_id": "added_to_loser",
                                       "detail": f"Added at {t['open_price']} while a {_dir(t)} from {u['open_price']} was losing"})
                break

    max_daily_loss_pct = risk_cfg["max_daily_loss_pct"]
    daily_progress = compute_daily_progress(sorted_trades)
    day_running_pnl: dict[str, float] = {}
    for t in sorted_trades:
        if t.get("balance_after") is None:
            continue
        day = t["close_time"][:10]
        start_balance = daily_progress[day]["start_balance"]
        day_running_pnl[day] = day_running_pnl.get(day, 0.0) + t["pnl"]
        if start_balance:
            loss_pct = -day_running_pnl[day] / start_balance * 100
            if loss_pct >= max_daily_loss_pct:
                flags[t["id"]].append({
                    "rule_id": "daily_loss_limit_breached",
                    "detail": f"Day's cumulative loss {loss_pct:.1f}% >= {max_daily_loss_pct}% limit",
                })

    max_risk_per_trade_pct = risk_cfg["max_risk_per_trade_pct"]
    for t in sorted_trades:
        if not t.get("risk_amount") or t.get("balance_after") is None:
            continue
        balance_before = t["balance_after"] - t["pnl"]
        if balance_before:
            risk_pct = t["risk_amount"] / balance_before * 100
            if risk_pct > max_risk_per_trade_pct:
                flags[t["id"]].append({
                    "rule_id": "oversize_risk",
                    "detail": f"Risked {risk_pct:.1f}% of balance (limit {max_risk_per_trade_pct}%)",
                })

    return flags
