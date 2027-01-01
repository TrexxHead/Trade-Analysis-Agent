"""Spend control for paid model calls (Atlas on the OpenAI API).

Every call is estimated BEFORE it is made and refused if it could take the day or the month past your cap. Actual
spend is logged from the provider's own token counts. Prices are per 1M tokens, Standard tier, from OpenAI's pricing
page (developers.openai.com/api/docs/pricing, read Dec 2026). A model that isn't in the table is charged at a
deliberately high price, so a typo can't run up a bill unnoticed.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

USAGE_KEY = "agent_usage"
PRICES = {   # model: (input, cached input, output) USD per 1M tokens
    "gpt-6-luna": (0.10, 0.01, 0.50),
    "gpt-6.1-terra": (1.00, 0.05, 5.00),
    "gpt-6.2-sol": (2.00, 0.10, 10.00),
    "gpt-5.6-luna": (0.20, 0.02, 1.20),
    "gpt-5.4-nano": (0.20, 0.02, 1.25),
    "gpt-5.4-mini": (0.75, 0.075, 4.50),
    "gpt-4.1-mini": (0.40, 0.10, 1.60),
    "gpt-4o-mini": (0.15, 0.075, 0.60),
}
UNKNOWN_PRICE = (5.00, 0.50, 30.00)
DEFAULT = {"monthly_usd": 1.00, "daily_usd": 0.10}
HARD_MAX_MONTHLY = 50.0


class OverBudget(Exception):
    pass


def price(model: str) -> tuple[float, float, float]:
    return PRICES.get(model, UNKNOWN_PRICE)


def cost(model: str, input_tokens: int, output_tokens: int, cached_tokens: int = 0) -> float:
    pi, pc, po = price(model)
    fresh = max(0, input_tokens - cached_tokens)
    return (fresh * pi + cached_tokens * pc + output_tokens * po) / 1_000_000


def estimate(model: str, prompt_chars: int, max_output_tokens: int) -> float:
    """Worst case for one call: 3 characters a token (real text averages about 4), no cache discount, every output token used."""
    return cost(model, prompt_chars // 3 + 50, max_output_tokens)


def caps(settings: dict) -> dict:
    a = (settings or {}).get("atlas") or {}
    m = min(HARD_MAX_MONTHLY, max(0.0, float(a.get("monthly_usd", DEFAULT["monthly_usd"]))))
    d = min(m, max(0.0, float(a.get("daily_usd", DEFAULT["daily_usd"]))))
    return {"monthly_usd": m, "daily_usd": d}


def _today(now: datetime) -> str:
    return now.astimezone(timezone.utc).date().isoformat()


def usage(conn, now: datetime | None = None) -> dict:
    from src.store.db import kv_get
    now = now or datetime.now(timezone.utc)
    log = kv_get(conn, USAGE_KEY, {}) or {}
    day, month = _today(now), _today(now)[:7]
    d = log.get(day) or {}
    m = [v for k, v in log.items() if k.startswith(month)]
    return {"today_usd": round(d.get("usd", 0.0), 6), "today_calls": d.get("calls", 0),
            "month_usd": round(sum(v.get("usd", 0.0) for v in m), 6), "month_calls": sum(v.get("calls", 0) for v in m),
            "month_tokens": sum(v.get("in", 0) + v.get("out", 0) for v in m), "refused_today": d.get("refused", 0)}


def check(conn, settings: dict, est_usd: float, now: datetime | None = None) -> None:
    c, u = caps(settings), usage(conn, now)
    if c["monthly_usd"] <= 0:
        raise OverBudget("Atlas's monthly cap is $0, so no calls are made.")
    if u["month_usd"] + est_usd > c["monthly_usd"]:
        _bump(conn, now, refused=1)
        raise OverBudget(f"Monthly cap reached (${u['month_usd']:.2f} of ${c['monthly_usd']:.2f}).")
    if u["today_usd"] + est_usd > c["daily_usd"]:
        _bump(conn, now, refused=1)
        raise OverBudget(f"Today's cap reached (${u['today_usd']:.3f} of ${c['daily_usd']:.2f}).")


def log(conn, usd: float, input_tokens: int, output_tokens: int, now: datetime | None = None) -> None:
    _bump(conn, now, usd=usd, calls=1, i=input_tokens, o=output_tokens)


def _bump(conn, now, usd=0.0, calls=0, i=0, o=0, refused=0) -> None:
    from src.store.db import kv_get, kv_set
    now = now or datetime.now(timezone.utc)
    lg = kv_get(conn, USAGE_KEY, {}) or {}
    k = _today(now)
    d = lg.get(k) or {"usd": 0.0, "calls": 0, "in": 0, "out": 0, "refused": 0}
    d["usd"] = d.get("usd", 0.0) + usd
    d["calls"] = d.get("calls", 0) + calls
    d["in"], d["out"] = d.get("in", 0) + i, d.get("out", 0) + o
    d["refused"] = d.get("refused", 0) + refused
    lg[k] = d
    cutoff = _today(now - timedelta(days=400))
    kv_set(conn, USAGE_KEY, {kk: vv for kk, vv in lg.items() if kk >= cutoff})
