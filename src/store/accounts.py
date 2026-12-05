"""Live and demo MT5 accounts side by side.

* Every account Kora sees is registered with its type (REAL / DEMO / CONTEST,
  straight from MT5's account_info), so any trade or position can be shown
  with a LIVE or DEMO badge by its account number.
* Your live account stays the primary one (balance, equity curve, sizing,
  risk). A demo account is kept next to it - its own balance, positions and
  trades - and shows up everywhere with a DEMO badge.
* If only a demo has ever been seen, it is used as the primary so nothing
  breaks for demo-only use.

Where the data comes from: the Kora service reads the terminal it's attached
to; a second terminal (e.g. the demo) is read by
`python scripts/sync_agent.py --local --path "C:\\...\\terminal64.exe"`,
or pushed to the cloud the same way without --local.
"""
from __future__ import annotations

from datetime import datetime, timezone

from src.store.db import kv_get, kv_set

REG = "account_registry"
EXTRA = "accounts_extra"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def register(conn, acct: dict) -> None:
    if not acct or not acct.get("login"):
        return
    reg = kv_get(conn, REG, {}) or {}
    key = str(acct["login"])
    reg[key] = {"type": acct.get("type") or "REAL", "server": acct.get("server"), "broker": acct.get("broker"),
                "currency": acct.get("currency"), "last_seen": _now()}
    kv_set(conn, REG, reg)


def registry(conn) -> dict:
    return kv_get(conn, REG, {}) or {}


def kind(conn_or_reg, account_id) -> str:
    """'live' | 'demo' | '' for a trade/position's account number."""
    reg = conn_or_reg if isinstance(conn_or_reg, dict) else registry(conn_or_reg)
    t = (reg.get(str(account_id)) or {}).get("type")
    if not t:
        return ""
    return "demo" if t in ("DEMO", "CONTEST") else "live"


def is_demo(acct: dict) -> bool:
    return (acct or {}).get("type") in ("DEMO", "CONTEST")


def live_seen(conn) -> bool:
    return any(v.get("type") == "REAL" for v in registry(conn).values())


def goes_to_primary(conn, acct: dict) -> bool:
    """A live account is primary; a demo only when no live account has ever been seen."""
    return not is_demo(acct) or not live_seen(conn)


def tag_positions(positions: list[dict], acct: dict) -> list[dict]:
    lab = "demo" if is_demo(acct) else "live"
    return [{**p, "account": str(acct.get("login", "")), "acct_kind": lab} for p in positions or []]


def store_extra(conn, acct: dict, positions: list[dict], orders: list[dict] | None = None, via: str = "") -> None:
    ex = kv_get(conn, EXTRA, {}) or {}
    ex[str(acct["login"])] = {"account": acct, "positions": tag_positions(positions, acct), "orders": orders or [],
                              "at": _now(), "via": via}
    kv_set(conn, EXTRA, ex)


def extras(conn, max_age_h: float = 72) -> list[dict]:
    """Secondary (normally demo) accounts seen recently, newest first."""
    out = []
    for login, e in (kv_get(conn, EXTRA, {}) or {}).items():
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(e["at"])).total_seconds() / 3600
        except (KeyError, ValueError):
            continue
        if age <= max_age_h:
            a = e.get("account") or {}
            pos = e.get("positions") or []
            out.append({**e, "login": login, "age_h": age, "stale": age > 0.05,
                        "open_pl": sum(p.get("profit", 0) + p.get("swap", 0) for p in pos)})
    return sorted(out, key=lambda e: e["age_h"])


def all_positions(conn) -> list[dict]:
    """Primary positions + every recent secondary account's, each tagged live/demo."""
    acct = kv_get(conn, "account") or {}
    prim = kv_get(conn, "positions", []) or []
    out = [p if p.get("acct_kind") else {**p, "account": str(acct.get("login", "")), "acct_kind": "demo" if is_demo(acct) else "live"}
           for p in prim]
    for e in extras(conn, max_age_h=0.5):     # only positions we know are current
        out += e["positions"]
    return out


def freshness(conn) -> dict:
    """How current the main (live) account figures are, and which account the terminal is showing."""
    seen = kv_get(conn, "account_seen") or {}
    term = kv_get(conn, "terminal_account") or {}
    out = {"age_s": None, "terminal_login": term.get("login"), "terminal_type": term.get("type"), "reading_demo_only": False}
    if seen.get("at"):
        out["age_s"] = (datetime.now(timezone.utc) - datetime.fromisoformat(seen["at"])).total_seconds()
    if term.get("type") in ("DEMO", "CONTEST") and live_seen(conn):
        try:
            tage = (datetime.now(timezone.utc) - datetime.fromisoformat(term["at"])).total_seconds()
        except (KeyError, ValueError):
            tage = 9e9
        out["reading_demo_only"] = tage < 120 and (out["age_s"] is None or out["age_s"] > 120)
    return out


def apply_snapshot(conn, acct: dict, positions: list[dict], orders: list[dict] | None = None,
                   specs: dict | None = None, trades: list[dict] | None = None, via: str = "") -> str:
    """Store one account's state in the right place. Returns 'primary' or 'extra'."""
    register(conn, acct)
    if trades:
        from src.store.db import upsert_trades
        upsert_trades(conn, trades)
    if acct.get("login") and not goes_to_primary(conn, acct):
        store_extra(conn, acct, positions, orders, via)
        return "extra"
    kv_set(conn, "account", acct)
    kv_set(conn, "account_seen", {"at": _now(), "login": acct.get("login"), "via": via})
    kv_set(conn, "positions", tag_positions(positions, acct))
    if orders is not None:
        kv_set(conn, "orders", orders)
    if specs:
        kv_set(conn, "symbol_specs", specs)
    return "primary"
