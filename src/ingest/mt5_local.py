"""Free, direct access to your own MetaTrader 5 terminal via MetaQuotes'
official `MetaTrader5` Python package (Windows only).

The package talks to the MT5 terminal running on the same PC over local
IPC - no cloud bridge, no API key, no cost. Requirements:
  - the Deriv MT5 terminal installed, open and logged in to your account
  - Tools -> Options -> Expert Advisors -> "Allow algorithmic trading" is NOT
    required: Kora only reads data, it never sends orders.
Optional .env keys if the terminal isn't auto-detected or you want it to log
in for you: MT5_PATH (path to terminal64.exe), MT5_LOGIN, MT5_PASSWORD,
MT5_SERVER.

Bar/deal times from MT5 are the broker server's clock expressed as epoch
seconds; Deriv's MT5 servers run on GMT, so they're treated as UTC.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

TF = {"M1": "TIMEFRAME_M1", "M5": "TIMEFRAME_M5", "M15": "TIMEFRAME_M15", "M30": "TIMEFRAME_M30",
      "H1": "TIMEFRAME_H1", "H4": "TIMEFRAME_H4", "D1": "TIMEFRAME_D1"}

_mt5 = None


def _iso(epoch: int | float) -> str:
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).isoformat()


def available() -> bool:
    try:
        import MetaTrader5  # noqa: F401
        return True
    except ImportError:
        return False


def find_terminals() -> list[str]:
    """terminal64.exe files in the usual install places (for a helpful error message)."""
    import glob
    roots = [os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
             os.path.join(os.environ.get("APPDATA", ""), "..", "Local", "Programs")]
    out = []
    for r in roots:
        if r and os.path.isdir(r):
            out += glob.glob(os.path.join(r, "*", "terminal64.exe")) + glob.glob(os.path.join(r, "*", "*", "terminal64.exe"))
    return sorted({os.path.normpath(p) for p in out})[:6]


MT5_KEYS = ("MT5_PATH", "MT5_LOGIN", "MT5_PASSWORD", "MT5_SERVER")
ENV_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env")


def refresh_env() -> None:
    """Re-read the MT5_* lines from .env, so a corrected MT5_PATH applies on the next retry - no restart.
    .env wins over a stale Windows environment variable of the same name."""
    try:
        from dotenv import dotenv_values
        vals = dotenv_values(ENV_FILE)
    except Exception:
        return
    if os.environ.get("KORA_MT5_PATH_LOCKED"):     # set by the demo reader, which passes its own --path
        return
    for k in MT5_KEYS:
        if k in vals:
            if vals[k]:
                os.environ[k] = vals[k]
            else:
                os.environ.pop(k, None)


def connect():
    """Initialise (once) and return the MetaTrader5 module, or raise with a
    readable reason."""
    global _mt5
    if _mt5 is not None and _mt5.terminal_info() is not None:
        return _mt5
    try:
        import MetaTrader5 as mt5
    except ImportError as e:
        raise RuntimeError("The MetaTrader5 package isn't installed (Windows only): pip install MetaTrader5") from e
    refresh_env()
    kwargs = {}
    if os.environ.get("MT5_PATH"):
        path = os.environ["MT5_PATH"].strip().strip('"').strip("'")
        if not os.path.isfile(path):
            found = find_terminals()
            hint = (" MT5 installs found on this PC: " + " | ".join(found)) if found else \
                " Find yours: with MT5 open, run in PowerShell:  Get-Process terminal64 | Select-Object Path"
            raise RuntimeError(f"MT5_PATH in .env points to a file that doesn't exist ({path}).{hint}")
        kwargs["path"] = path
    if os.environ.get("MT5_LOGIN"):
        kwargs.update(login=int(os.environ["MT5_LOGIN"]), password=os.environ.get("MT5_PASSWORD", ""),
                      server=os.environ.get("MT5_SERVER", ""))
    if not mt5.initialize(**kwargs):
        code, msg = mt5.last_error()
        raise RuntimeError(f"Couldn't connect to the MT5 terminal ({code}: {msg}). Is it open and logged in?")
    _mt5 = mt5
    return mt5


def ensure_symbol(symbol: str) -> None:
    mt5 = connect()
    if not mt5.symbol_select(symbol, True):
        raise RuntimeError(f"Symbol '{symbol}' not found in MT5 Market Watch - check config/instruments.yaml")


def candles(symbol: str, tf: str, count: int, end: datetime | None = None) -> list[dict]:
    mt5 = connect()
    ensure_symbol(symbol)
    frame = getattr(mt5, TF[tf])
    if end is None:
        rates = mt5.copy_rates_from_pos(symbol, frame, 0, count)
    else:
        rates = mt5.copy_rates_from(symbol, frame, end, count)
    if rates is None:
        code, msg = mt5.last_error()
        raise RuntimeError(f"No {tf} history for {symbol} ({code}: {msg})")
    return [{"time": _iso(r["time"]), "open": float(r["open"]), "high": float(r["high"]), "low": float(r["low"]),
             "close": float(r["close"]), "volume": int(r["tick_volume"])} for r in rates]


def candle_history(symbol: str, tf: str, days: int) -> list[dict]:
    from datetime import timedelta
    mt5 = connect()
    ensure_symbol(symbol)
    now = datetime.now(timezone.utc)
    rates = mt5.copy_rates_range(symbol, getattr(mt5, TF[tf]), now - timedelta(days=days), now)
    if rates is None:
        code, msg = mt5.last_error()
        raise RuntimeError(f"No {tf} history for {symbol} ({code}: {msg})")
    return [{"time": _iso(r["time"]), "open": float(r["open"]), "high": float(r["high"]), "low": float(r["low"]),
             "close": float(r["close"]), "volume": int(r["tick_volume"])} for r in rates]


_NO_TICK: dict[str, float] = {}     # symbol -> when we last asked MT5 to add it to Market Watch
RESELECT_S = 60


def tick(symbol: str) -> dict | None:
    """The latest bid/ask, or None. Never waits: the feed calls this for every live market every 2 s, and the old
    version slept up to 3 s per market with no price (closed, or not on the account), freezing every price in the
    hub for as long. A market with no tick is asked into Market Watch at most once a minute; its price shows up on
    a later tick once the server streams one."""
    import time
    mt5 = connect()
    t = mt5.symbol_info_tick(symbol)
    if t is None or not t.bid:
        last = _NO_TICK.get(symbol)
        if last is None or time.monotonic() - last >= RESELECT_S:
            _NO_TICK[symbol] = time.monotonic()
            mt5.symbol_select(symbol, True)
        return None
    _NO_TICK.pop(symbol, None)
    # MT5 charts and Market Watch show the bid, so the hub does too
    return {"bid": t.bid, "ask": t.ask, "price": t.bid, "time": _iso(t.time)}


def symbol_spec(symbol: str) -> dict | None:
    """Broker's own precision and contract details for a symbol."""
    mt5 = connect()
    i = mt5.symbol_info(symbol)
    if i is None:
        return None
    tick_value = getattr(i, "trade_tick_value_loss", 0) or getattr(i, "trade_tick_value", 0)
    return {"digits": int(i.digits), "point": getattr(i, "point", None), "tick_size": getattr(i, "trade_tick_size", None),
            "tick_value": tick_value, "volume_min": getattr(i, "volume_min", None), "volume_step": getattr(i, "volume_step", None),
            "contract_size": getattr(i, "trade_contract_size", None), "spread_points": getattr(i, "spread", None)}


def margin_per_lot(symbol: str, direction: str, price: float) -> float | None:
    """Margin the broker would require for 1.0 lot (MT5's read-only calculator)."""
    mt5 = connect()
    kind = mt5.ORDER_TYPE_BUY if direction in ("long", "buy") else mt5.ORDER_TYPE_SELL
    m = mt5.order_calc_margin(kind, symbol, 1.0, price)
    return float(m) if m is not None else None


def day_open(symbol: str) -> float | None:
    mt5 = connect()
    r = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_D1, 0, 1)
    return float(r[0]["open"]) if r is not None and len(r) else None


def health() -> dict:
    """terminal = the MT5 app answers; broker = it is logged in and connected."""
    try:
        mt5 = connect()
        info = mt5.terminal_info()
        return {"terminal": info is not None, "broker": bool(getattr(info, "connected", True)) if info else False}
    except Exception as e:
        return {"terminal": False, "broker": False, "error": str(e)}


ORDER_TYPES = {2: ("buy", "limit"), 3: ("sell", "limit"), 4: ("buy", "stop"), 5: ("sell", "stop"),
               6: ("buy", "stop limit"), 7: ("sell", "stop limit")}


def orders(by_symbol: dict[str, dict]) -> list[dict]:
    """Pending (not yet triggered) orders in the terminal."""
    mt5 = connect()
    out = []
    for o in mt5.orders_get() or []:
        side, kind = ORDER_TYPES.get(o.type, ("?", f"type {o.type}"))
        meta = by_symbol.get(o.symbol, {})
        out.append({"id": str(o.ticket), "symbol": o.symbol, "code": meta.get("code", o.symbol), "direction": side,
                    "order_type": kind, "volume": getattr(o, "volume_current", None) or getattr(o, "volume_initial", None),
                    "price": o.price_open, "stop_loss": o.sl or None, "take_profit": o.tp or None,
                    "placed": _iso(o.time_setup), "comment": o.comment or None})
    return out


def account() -> dict:
    mt5 = connect()
    a = mt5.account_info()
    if a is None:
        return {}
    mode = {0: "DEMO", 1: "CONTEST", 2: "REAL"}.get(a.trade_mode, str(a.trade_mode))
    return {"login": a.login, "server": a.server, "broker": a.company, "currency": a.currency,
            "balance": a.balance, "equity": a.equity, "margin": a.margin, "free_margin": a.margin_free,
            "leverage": a.leverage, "type": mode, "name": a.name}


def positions(by_symbol: dict[str, dict]) -> list[dict]:
    mt5 = connect()
    out = []
    for p in mt5.positions_get() or []:
        info = mt5.symbol_info(p.symbol)
        risk = None
        if p.sl and info and info.trade_tick_size:
            tick_value = getattr(info, "trade_tick_value_loss", 0) or info.trade_tick_value
            risk = abs(p.price_open - p.sl) / info.trade_tick_size * tick_value * p.volume
        meta = by_symbol.get(p.symbol, {})
        out.append({
            "id": str(p.ticket), "symbol": p.symbol, "code": meta.get("code", p.symbol),
            "kind": meta.get("kind", "Other"), "digits": meta.get("digits", info.digits if info else 2),
            "direction": "buy" if p.type == 0 else "sell", "volume": p.volume,
            "open_price": p.price_open, "current_price": p.price_current,
            "stop_loss": p.sl or None, "take_profit": p.tp or None,
            "profit": p.profit, "swap": p.swap, "commission": 0.0,
            "open_time": _iso(p.time), "comment": p.comment or None, "risk_amount": risk,
        })
    return out


def fetch_trades(date_from: datetime, date_to: datetime) -> list[dict]:
    """Closed trades from the terminal's deal history, grouped into one row
    per position (same shape as the MetaApi ingest)."""
    from src.ingest.metatrader import group_into_trades
    mt5 = connect()
    deals = mt5.history_deals_get(date_from, date_to) or []
    entry = {0: "DEAL_ENTRY_IN", 1: "DEAL_ENTRY_OUT", 2: "DEAL_ENTRY_INOUT", 3: "DEAL_ENTRY_OUT_BY"}
    dtype = {0: "DEAL_TYPE_BUY", 1: "DEAL_TYPE_SELL"}
    mapped = [{
        "id": str(d.ticket), "type": dtype.get(d.type, f"DEAL_TYPE_{d.type}"), "entryType": entry.get(d.entry),
        "positionId": str(d.position_id) if d.position_id else None, "time": _iso(d.time),
        "symbol": d.symbol, "volume": d.volume, "price": d.price, "profit": d.profit,
        "commission": d.commission, "swap": d.swap,
        "fee": getattr(d, "fee", 0), "reason": getattr(d, "reason", None),   # S3: stop/target fills are told apart
    } for d in deals]
    acct = account()
    return group_into_trades(str(acct.get("login", "mt5")), mapped)


def fetch_cash_flows(date_from: datetime, date_to: datetime) -> list[dict]:
    """Deposits, withdrawals and broker credit from the terminal's deal history (read-only), for the
    flow-adjusted drawdown (src/governance/drawdown.py)."""
    from src.governance.drawdown import flows_from_deals
    mt5 = connect()
    deals = mt5.history_deals_get(date_from, date_to) or []
    return flows_from_deals([{"id": str(d.ticket), "type": d.type, "time": _iso(d.time), "profit": d.profit}
                             for d in deals if d.type in (2, 3)])


# The MetaTrader5 package talks to one terminal over a single link; Kora calls it from the live loop
# and from background research at the same time, so every call is serialised.
import functools as _ft
import threading as _th

_MT5_LOCK = _th.RLock()


def _serialised(fn):
    @_ft.wraps(fn)
    def wrap(*a, **k):
        with _MT5_LOCK:
            return fn(*a, **k)
    return wrap


for _name in ("connect", "health", "account", "positions", "orders", "tick", "candles", "candle_history", "symbol_spec",
              "day_open", "margin_per_lot", "fetch_trades", "ensure_symbol"):
    if _name in globals() and callable(globals()[_name]):
        globals()[_name] = _serialised(globals()[_name])
