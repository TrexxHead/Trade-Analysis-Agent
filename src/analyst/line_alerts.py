"""Line alerts (K13-b): "tell me when price touches / closes beyond this line". Informational only.

A line alert never creates a plan, a decision or an order, and never counts toward the setup-alert cap. Each fires at
most once (dedupe by its ID), expires after its window, and is checked against live quotes (touch) or FINISHED bars
of its timeframe (close above / below - the forming candle never counts).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

KEY = "line_alerts"
KINDS = {"touch": "touches", "close_above": "closes above", "close_below": "closes below"}
MAX_HOURS = 24 * 14
KEEP = 100


def _now(now=None) -> datetime:
    return now or datetime.now(timezone.utc)


def _load(conn) -> list[dict]:
    from src.store.db import kv_get
    return kv_get(conn, KEY, []) or []


def _save(conn, rows: list[dict]) -> None:
    from src.store.db import kv_set
    live = [r for r in rows if r["status"] == "active"]
    done = sorted((r for r in rows if r["status"] != "active"), key=lambda r: r.get("ended_at") or "", reverse=True)
    kv_set(conn, KEY, live + done[:max(0, KEEP - len(live))])


def add(conn, code: str, price: float, kind: str = "touch", tf: str = "M15", hours: float = 24, note: str = "",
        current: float | None = None, now=None) -> dict:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    price = float(price)
    if price <= 0:
        raise ValueError("price must be positive")
    hours = max(0.25, min(MAX_HOURS, float(hours or 24)))
    t = _now(now)
    a = {"id": uuid.uuid4().hex[:10], "code": code.upper(), "price": price, "kind": kind, "tf": tf.upper(),
         "note": (note or "")[:200], "created_at": t.isoformat(), "expires_at": (t + timedelta(hours=hours)).isoformat(),
         "status": "active", "last": current}
    rows = _load(conn)
    rows.append(a)
    _save(conn, rows)
    return a


def remove(conn, aid: str, now=None) -> bool:
    rows = _load(conn)
    hit = False
    for r in rows:
        if r["id"] == aid and r["status"] == "active":
            r.update(status="cancelled", ended_at=_now(now).isoformat())
            hit = True
    _save(conn, rows)
    return hit


def listing(conn, code: str | None = None) -> list[dict]:
    return [r for r in _load(conn) if not code or r["code"] == code.upper()]


def _describe(a: dict) -> str:
    what = KINDS[a["kind"]] + ("" if a["kind"] == "touch" else f" (a {a['tf']} candle)")
    return f"{a['code']} {what} {a['price']:g}"


def check(conn, quotes: dict, bars_fn=None, now=None) -> list[dict]:
    """Evaluate every active alert. quotes: {code: {"price": ...}}; bars_fn(code, tf) -> candles (finished bars are
    selected here). Returns the alerts that fired on this pass, each with a message; expired ones are closed."""
    from src.ingest.quality import closed_bars
    t = _now(now)
    rows = _load(conn)
    fired = []
    for a in rows:
        if a["status"] != "active":
            continue
        if t >= datetime.fromisoformat(a["expires_at"]):
            a.update(status="expired", ended_at=t.isoformat())
            continue
        px = (quotes.get(a["code"]) or {}).get("price")
        hit, at = False, None
        if a["kind"] == "touch" and px is not None:
            last = a.get("last")
            if last is not None and (last - a["price"]) * (px - a["price"]) <= 0:
                hit, at = True, px
            a["last"] = px
        elif a["kind"] in ("close_above", "close_below") and bars_fn:
            try:
                done, _ = closed_bars(bars_fn(a["code"], a["tf"]) or [], a["tf"], t)
            except Exception:
                done = []
            from src.ingest.quality import TF_MIN
            step = timedelta(minutes=TF_MIN.get(a["tf"], 15))
            made = datetime.fromisoformat(a["created_at"])
            new = [b for b in done if datetime.fromisoformat(b["time"]) + step > made]     # closed after you set the line
            for b in new:
                if (a["kind"] == "close_above" and b["close"] > a["price"]) or (a["kind"] == "close_below" and b["close"] < a["price"]):
                    hit, at = True, b["close"]
                    break
        if hit:
            a.update(status="fired", ended_at=t.isoformat(), fired_price=at)
            a["message"] = (f"🔔 KORA · your line · {_describe(a)}" + (f" (now {at:g})" if at is not None else "")
                            + (f"\n{a['note']}" if a["note"] else "")
                            + "\nInformational only: not a setup, not a signal. Check the chart and decide.")
            fired.append(dict(a))
    _save(conn, rows)
    return fired
