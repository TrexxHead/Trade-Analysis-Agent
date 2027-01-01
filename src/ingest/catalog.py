"""Every market Deriv offers, as Kora instruments.

config/instruments.yaml stays the hand-checked core (your markets, with MT5 names you confirmed). This adds every other
market on Deriv's public feed (95 on 2026-12-31: forex, metals, stock indices, crypto and all the synthetics), so any of
them can be charted, researched or added to a list without typing anything in by hand.

Where the list comes from, newest first: kv deriv_catalog (refreshed daily by the service from Deriv's active_symbols
call), else config/deriv_markets.json (a copy committed with the code). Adding markets here costs nothing until one is
used: live prices stream only for the markets that need them (service.live_codes), and history is downloaded
incrementally into the candle store.

MT5 names for the added markets follow Deriv MT5's naming (forex/metals/crypto "EURJPY", synthetics and indices by
their display name). If one differs on your terminal it shows as an error for that market only; Deriv's feed still
serves its charts and history.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUNDLED = ROOT / "config" / "deriv_markets.json"
KV_KEY = "deriv_catalog"

KIND = {"forex": "Forex", "commodities": "Metals", "indices": "Indices", "cryptocurrency": "Crypto",
        "synthetic_index": "Synthetics"}
GROUP = {"major_pairs": "Forex majors", "minor_pairs": "Forex minors", "metals": "Metals",
         "americas_OTC": "Stock indices · Americas", "europe_OTC": "Stock indices · Europe",
         "asia_oceania_OTC": "Stock indices · Asia & Oceania", "non_stable_coin": "Crypto",
         "random_index": "Volatility & Range Break", "crash_index": "Boom & Crash", "jump_index": "Jump",
         "step_index": "Step", "random_daily": "Daily Reset (Bull/Bear)", "forex_basket": "Currency baskets",
         "commodity_basket": "Commodity baskets"}
INDEX_CODE = {"OTC_DJI": "US30", "OTC_NDX": "NAS100", "OTC_SPC": "US500", "OTC_AS51": "AUS200", "OTC_HSI": "HK50",
              "OTC_N225": "JP225", "OTC_AEX": "NETH25", "OTC_FCHI": "FRA40", "OTC_FTSE": "UK100", "OTC_GDAXI": "GER40",
              "OTC_SSMI": "SWI20", "OTC_SX5E": "EU50"}
INDEX_CCY = {"OTC_DJI": "USD", "OTC_NDX": "USD", "OTC_SPC": "USD", "OTC_AS51": "AUD", "OTC_HSI": "HKD", "OTC_N225": "JPY",
             "OTC_AEX": "EUR", "OTC_FCHI": "EUR", "OTC_FTSE": "GBP", "OTC_GDAXI": "EUR", "OTC_SSMI": "CHF", "OTC_SX5E": "EUR"}


def code_for(sym: str, name: str) -> str:
    """A short code in the same style as config/instruments.yaml (V75, BOOM1000, EURJPY, UK100...)."""
    if sym.startswith(("frx", "cry")):
        return sym[3:]
    if sym in INDEX_CODE:
        return INDEX_CODE[sym]
    m = re.fullmatch(r"R_(\d+)", sym)
    if m:
        return f"V{m.group(1)}"
    m = re.fullmatch(r"1HZ(\d+)V", sym)
    if m:
        return f"V{m.group(1)}S"
    m = re.fullmatch(r"(BOOM|CRASH)(\d+)N?", sym)
    if m:
        return f"{m.group(1)}{m.group(2)}"
    m = re.fullmatch(r"JD(\d+)", sym)
    if m:
        return f"JUMP{m.group(1)}"
    m = re.fullmatch(r"stpRNG(\d?)", sym)
    if m:
        return "STEP" if not m.group(1) else f"STEP{int(m.group(1)) * 100}"
    if sym.startswith("WLD"):
        return {"WLDXAU": "GOLDIDX"}.get(sym, sym[3:] + "IDX")
    if sym in ("RDBULL", "RDBEAR"):
        return sym[2:]
    return re.sub(r"[^A-Z0-9]", "", sym.upper())[:12]


def _digits(pip) -> int:
    try:
        s = f"{float(pip):.10f}".rstrip("0")
        return max(0, len(s.split(".")[1])) if "." in s else 0
    except (TypeError, ValueError):
        return 2


def _mt5_name(sym: str, name: str, kind: str) -> str:
    if sym.startswith(("frx", "cry")):
        return sym[3:]
    return name


def instrument(row: dict) -> dict:
    """One Deriv market as a Kora instrument dict (same fields as config/instruments.yaml)."""
    sym, name = row["deriv_symbol"], row.get("name") or row["deriv_symbol"]
    kind = KIND.get(row.get("market"), "Synthetics")
    code = code_for(sym, name)
    if kind == "Forex":
        ccy = [code[:3], code[3:6]]
    elif kind == "Metals":
        ccy = ["USD"]
    elif kind == "Indices":
        ccy = [INDEX_CCY.get(sym, "USD")]
    elif sym.startswith("WLD") and sym != "WLDXAU":
        ccy = [sym[3:]]
    else:
        ccy = []
    out = {"code": code, "symbol": _mt5_name(sym, name, kind), "deriv_symbol": sym,
           "name": name.replace(" Index", "").replace("/", " / ") if kind != "Indices" else name,
           "kind": kind, "group": GROUP.get(row.get("submarket"), (row.get("submarket") or "Other").replace("_", " ").title()),
           "digits": _digits(row.get("pip")), "currencies": ccy, "auto": True}
    if sym.startswith("BOOM"):
        out["spikes"] = "up"
    elif sym.startswith("CRASH"):
        out["spikes"] = "down"
    return out


def rows(conn=None) -> list[dict]:
    """The Deriv market list: the service's daily copy if there is one, else the committed one."""
    if conn is not None:
        try:
            from src.store.db import kv_get
            got = (kv_get(conn, KV_KEY) or {}).get("markets")
            if got:
                return got
        except Exception:
            pass
    try:
        return json.loads(BUNDLED.read_text(encoding="utf-8")).get("markets") or []
    except (OSError, ValueError):
        return []


def extra(known: list[dict], conn=None) -> list[dict]:
    """Deriv markets that config/instruments.yaml doesn't already have (matched by Deriv symbol, then code)."""
    have_sym = {m.get("deriv_symbol") for m in known if m.get("deriv_symbol")}
    have_code = {m["code"] for m in known}
    out = []
    for r in rows(conn):
        if r.get("deriv_symbol") in have_sym:
            continue
        m = instrument(r)
        if m["code"] in have_code:
            continue
        have_code.add(m["code"])
        out.append(m)
    return out


def groups(known: list[dict]) -> dict[str, str]:
    """code -> group label for the core instruments, using the Deriv list where it knows the market."""
    by_sym = {r["deriv_symbol"]: r for r in rows()}
    out = {}
    for m in known:
        r = by_sym.get(m.get("deriv_symbol") or "")
        out[m["code"]] = GROUP.get((r or {}).get("submarket"), m.get("kind") or "Other")
    return out


def parse_active_symbols(payload: list[dict]) -> list[dict]:
    """Deriv's active_symbols answer (new or legacy field names) -> the stored rows."""
    out = []
    for x in payload or []:
        sym = x.get("underlying_symbol") or x.get("symbol")
        if not sym:
            continue
        out.append({"deriv_symbol": sym, "name": x.get("underlying_symbol_name") or x.get("display_name") or sym,
                    "market": x.get("market"), "submarket": x.get("submarket"), "pip": x.get("pip_size") or x.get("pip"),
                    "open": bool(x.get("exchange_is_open", 1)), "suspended": bool(x.get("is_trading_suspended", 0))})
    return sorted(out, key=lambda r: (r["market"] or "", r["submarket"] or "", r["deriv_symbol"]))


async def refresh(conn, call) -> int:
    """Re-read Deriv's market list (call = an async function sending one request on the feed's socket). Keeps the
    old list if Deriv answers with nothing. Returns how many markets it now knows."""
    from datetime import datetime, timezone

    from src.store.db import kv_set
    msg = await call({"active_symbols": "brief"})
    got = parse_active_symbols(msg.get("active_symbols") or [])
    if len(got) >= 20:
        kv_set(conn, KV_KEY, {"at": datetime.now(timezone.utc).isoformat(), "markets": got})
    return len(got)
