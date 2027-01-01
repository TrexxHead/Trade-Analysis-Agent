"""Your own guardrails: a daily loss limit, a maximum number of trades a day and a wide-spread warning.

Informational only. They warn on Today, on the chart's position tool and in the brief's position section;
they never block, close or place anything (Kora is read-only, ADR-001). Each limit is off until you set it
in Settings (0 = off), except the spread warning, which defaults to 10% of the stop like the brief's spread line.

The trading day is the New York day (17:00 New York roll is the FX convention, but your P&L calendar and
journal use the calendar day in Jamaica, which is New York winter time), so a day here runs 00:00-24:00 New York.
Only the live account counts: demo trades are practice.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    NY = ZoneInfo("America/New_York")
except Exception:          # Windows without tzdata: Jamaica time (UTC-5)
    NY = timezone(timedelta(hours=-5))

DEFAULTS = {"daily_loss_pct": 0.0, "max_trades_day": 0, "spread_warn_pct": 10.0}


def _dt(t: str) -> datetime:
    d = datetime.fromisoformat(str(t).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def settings_of(settings: dict) -> dict:
    g = {**DEFAULTS, **((settings or {}).get("guardrails") or {})}
    g["daily_loss_pct"] = max(0.0, min(50.0, float(g.get("daily_loss_pct") or 0)))
    g["max_trades_day"] = max(0, min(100, int(g.get("max_trades_day") or 0)))
    g["spread_warn_pct"] = max(0.0, min(100.0, float(g.get("spread_warn_pct") or 0)))
    return g


def today_stats(trades: list[dict], positions: list[dict], demo_of=None, now: datetime | None = None) -> dict:
    """Closed P&L and trades opened today (New York day), demo accounts left out, plus open positions opened today.
    demo_of(account_id) -> True for a demo account (src/store/accounts.kind); without it every trade counts."""
    now = now or datetime.now(timezone.utc)
    day = now.astimezone(NY).date()
    live = [t for t in trades if not (demo_of and demo_of(t.get("account_id")))]
    closed = [t for t in live if _dt(t["close_time"]).astimezone(NY).date() == day]
    opened = {t.get("id") or t["open_time"] for t in live if _dt(t["open_time"]).astimezone(NY).date() == day}
    for p in positions or []:
        if p.get("acct_kind") == "demo" or not p.get("open_time"):
            continue
        try:
            if _dt(p["open_time"]).astimezone(NY).date() == day:
                opened.add(p.get("ticket") or p["open_time"])
        except ValueError:
            continue
    return {"day": day.isoformat(), "closed_pnl": round(sum(t.get("pnl") or 0 for t in closed), 2),
            "closed_n": len(closed), "opened_n": len(opened), "demo_excluded": demo_of is not None}


def status(settings: dict, trades: list[dict], positions: list[dict], equity: float | None, demo_of=None,
           now: datetime | None = None) -> dict:
    g = settings_of(settings)
    st = today_stats(trades, positions, demo_of, now)
    warns = []
    start_equity = (equity - st["closed_pnl"]) if equity else None      # equity at the start of the day, closed trades removed
    loss_pct = (-st["closed_pnl"] / start_equity * 100) if start_equity and start_equity > 0 and st["closed_pnl"] < 0 else 0.0
    st["loss_pct"] = round(loss_pct, 2)
    if g["daily_loss_pct"]:
        if equity is None:
            warns.append({"key": "daily_loss", "level": "info", "text": "Daily loss limit is set, but the account equity isn't known yet."})
        elif loss_pct >= g["daily_loss_pct"]:
            warns.append({"key": "daily_loss", "level": "stop",
                          "text": f"Today's closed loss is {loss_pct:.1f}% of your starting equity: your {g['daily_loss_pct']:g}% daily limit is reached. Your rule says stop for today."})
        elif loss_pct >= g["daily_loss_pct"] * 0.75:
            warns.append({"key": "daily_loss", "level": "warn",
                          "text": f"Today's closed loss is {loss_pct:.1f}%, close to your {g['daily_loss_pct']:g}% daily limit."})
    if g["max_trades_day"]:
        if st["opened_n"] >= g["max_trades_day"]:
            warns.append({"key": "max_trades", "level": "stop",
                          "text": f"You've opened {st['opened_n']} trades today: your limit is {g['max_trades_day']}."})
        elif st["opened_n"] == g["max_trades_day"] - 1:
            warns.append({"key": "max_trades", "level": "warn", "text": f"One trade left under your {g['max_trades_day']}-a-day limit."})
    return {"settings": g, "today": st, "warnings": warns, "informational": True}


def spread_warning(spread: float | None, stop_distance: float | None, settings: dict) -> str | None:
    g = settings_of(settings)
    if not g["spread_warn_pct"] or not spread or not stop_distance:
        return None
    pct = spread / stop_distance * 100
    return f"Spread is {pct:.0f}% of the stop (your warning is {g['spread_warn_pct']:g}%)" if pct >= g["spread_warn_pct"] else None
