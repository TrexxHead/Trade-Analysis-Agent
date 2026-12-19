"""Review A27/A29: account drawdown from its high, with deposits and withdrawals taken out, and the optional pause.

Why time-weighted: the raw equity peak is wrong both ways. A deposit lifts equity and hides a real loss; a withdrawal
drops equity and looks like a loss that never happened. So the equity history (kv `equity_history`, one point every
5 minutes, written by the service) is turned into a growth index where each step's cash flow is removed:

    r_i = (E_i - F_i) / E_(i-1) - 1        F_i = net deposits (+) / withdrawals (-) between the two points
    index_i = index_(i-1) * (1 + r_i)      drawdown = 1 - index / max(index so far)

Cash flows come from the terminal's read-only deal history (balance and credit deals), saved in kv `cash_flows` by
the service. Without them the figure is labelled "flows unknown": a deposit then shows as growth and a withdrawal as a
loss, and the page says so.

The pause (`governance.drawdown_pause_pct`, 0 = off, the default) stops NEW setups from being eligible while the
drawdown is at or past your limit. It never touches a trade, never resizes anything, and warnings about your open
positions keep working. It lifts by itself when the drawdown recovers below the limit, or when you change the limit.
"""
from __future__ import annotations

from datetime import datetime, timezone

FLOW_TYPES = {"DEAL_TYPE_BALANCE", "DEAL_TYPE_CREDIT", 2, 3}   # deposits/withdrawals and broker credit


def _t(x):
    d = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def flows_from_deals(deals: list[dict]) -> list[dict]:
    """Balance and credit deals (read-only history) -> [{id, time, amount}]. Trading deals are ignored."""
    out = []
    for d in deals or []:
        if d.get("type") in FLOW_TYPES and d.get("profit"):
            out.append({"id": str(d.get("id") or d.get("ticket") or d.get("time")), "time": d["time"],
                        "amount": float(d["profit"])})
    return sorted(out, key=lambda x: x["time"])


def merge_flows(old: list[dict], new: list[dict], keep: int = 500) -> list[dict]:
    by = {f["id"]: f for f in (old or [])}
    by.update({f["id"]: f for f in (new or [])})
    return sorted(by.values(), key=lambda f: f["time"])[-keep:]


def measure(history: list, flows: list[dict] | None, flows_known: bool = True) -> dict:
    """history: [[iso_time, equity], ...] oldest first. Returns the current drawdown (0..1) from the flow-adjusted high."""
    pts = []
    for row in history or []:
        try:
            pts.append((_t(row[0]), float(row[1])))
        except (TypeError, ValueError, IndexError):
            continue
    pts.sort(key=lambda p: p[0])
    res = {"points": len(pts), "drawdown": None, "peak_at": None, "flows_counted": 0, "flows_known": flows_known,
           "basis": "time-weighted, deposits and withdrawals removed" if flows_known
           else "flows unknown: deposits count as growth and withdrawals as losses"}
    if len(pts) < 2:
        res["basis"] = "not enough equity history yet"
        return res
    fl = sorted(((_t(f["time"]), float(f["amount"])) for f in (flows or [])), key=lambda f: f[0])
    idx = peak = 1.0
    peak_at = pts[0][0]
    j = 0
    while j < len(fl) and fl[j][0] <= pts[0][0]:
        j += 1
    for (t0, e0), (t1, e1) in zip(pts, pts[1:]):
        f = 0.0
        while j < len(fl) and fl[j][0] <= t1:
            f += fl[j][1]
            res["flows_counted"] += 1
            j += 1
        if e0 <= 0:
            continue
        idx *= max(0.0, (e1 - f) / e0)
        if idx > peak:
            peak, peak_at = idx, t1
    res["drawdown"] = round(max(0.0, 1 - idx / peak), 6) if peak > 0 else None
    res["peak_at"] = peak_at.isoformat()
    return res


def current(conn) -> dict:
    """The live account's drawdown from the stored history and cash flows."""
    from src.store.db import kv_get
    flows = kv_get(conn, "cash_flows")
    return measure(kv_get(conn, "equity_history", []) or [], (flows or {}).get("flows") or [],
                   flows_known=bool(flows and flows.get("synced_at")))
