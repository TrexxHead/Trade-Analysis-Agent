"""Instrument catalog, your watchlist, and user settings - shared by the Kora
service and the hub.

config/instruments.yaml is the catalog. Your watchlist (which instruments
Kora analyses and the hub shows by default) and any custom instruments you
add live in the database, edited from the hub."""
from __future__ import annotations

import copy
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
INSTRUMENTS_PATH = ROOT / "config" / "instruments.yaml"

DEFAULT_SETTINGS = {
    "interval_minutes": 15,       # how often Kora re-analyses the watchlist
    "alert_threshold": 65,        # min confidence (%) for a setup to trigger a notification
    "notify": {"setups": True, "snapshots": True, "mt5_snapshots": True, "watch": False, "news": True, "risk": True, "structure": False,
               "positions": True, "my_strategies": True, "focused": True, "quiet": True, "quiet_start": "22:00", "quiet_end": "07:00",
               "max_setups_day": 4, "cooldown_hours": 6, "unapproved_levels": False},
    "brief": {"enabled": True, "times": ["07:00", "13:00"], "weekdays_only": False},  # local time on the PC
    "evening": {"enabled": True, "time": "20:00"},   # night brief Mon-Fri, weekly recap on Saturday
    "rest_days": [6],             # no briefs at all on these weekdays (0 = Monday ... 6 = Sunday)
    "llm_narratives": False,      # write a "Kora's take" paragraph per breakdown via Claude (costs API tokens)
    "watchlist": None,            # list of codes; None = config default_watchlist
    "market_lists": {},
    "all_markets_history": True,           # your saved lists of markets {name: [codes]} (Markets page)
    "scan_list": None,            # which list Kora scans and alerts on; None = the watchlist
    "custom_instruments": [],     # user-added instruments (same fields as the catalog)
    "setups_off": {},
    "risk_pct": 1.0,              # % of equity to risk per trade when Kora sizes a plan
    "min_rr": 2.0,                # Kora aims for at least this reward:risk and says skip below it
    "appetite": "bold",
    "learn_from_demo": True,
    "readiness_checklist": False,
    "llm_budget": {"daily_tokens": 250000, "monthly_tokens": 4000000, "daily_calls": 300},   # K12-b caps; over them Kora falls back to rule-based text
    # Atlas, the independent reviewer on the OpenAI API (src/agents/). Runs only when OPENAI_API_KEY is in .env.
    # mode "shadow" changes nothing; "veto" (your switch, with a reason) can only downgrade an eligible setup to Watch.
    "atlas": {"enabled": True, "mode": "shadow", "required": False, "model": None, "monthly_usd": 1.0, "daily_usd": 0.10,
              "review_setups": True, "sample_per_day": 6, "daily_review": True, "daily_time": "21:30",
              "weekly_council": True, "weekly_time": "19:30", "research_critique": True,
              "reject_sample_rate": 0.10, "reject_max_day": 4},
    # markets Kora researches beyond your watchlist (more data = better learning; they don't alert unless you watch them)
    "research_universe": ["EURUSD", "GBPUSD", "USDJPY", "XPTUSD", "US30", "NAS100", "BTCUSD"],
    "autopilot": {"enabled": True, "auto_promote": False, "budget_minutes": 12, "every_hours": 24},      # Kora's habit learning includes your demo account's trades           # bold | balanced | careful - how hard Kora pushes on strong setups
    "max_risk_pct": 3.0,
    "growth_mode": True,          # small account: offer precision (lower-timeframe) entries when the min lot is too big
    "auto_tune": True,
    "strategies": None,           # your saved strategies (None = the built-in Boom/Crash ones)
    "modes": {},
    "research_live": True,        # let strategies that passed out-of-sample research feed Kora's plans                  # per instrument: kora | mine | both
    "active_strategy": {},        # per instrument: which saved strategy is switched on            # let Kora switch off setups that keep losing in paper trading          # a plan whose minimum lot risks more than this is marked not tradable             # {code: [setup ids Kora should not look for on that instrument]}
    "user_initial": "D",
    # Evidence governance (policy P1). Values are clamped to hard floors in src/governance/policy.py.
    "governance": {"kill_switch": False, "max_quote_age_s": 300, "max_spread_frac": 0.15, "min_net_rr": 1.0,
                   "news_guard_min": 60, "calendar_max_age_h": 36, "account_max_age_s": 900, "max_open_positions": 3,
                   "notify_exceptions": True},
    "backup": {"enabled": True, "every_hours": 1, "candles_every_hours": 24, "offsite_dir": None},
    # Feedback mirrors (K05): OFF until you choose a workspace/sheet and approve what is shared. See docs/feedback_sync.md.
    "feedback_sync": {"enabled": False, "destinations": [], "share": {"signal_ids": True}},
    "pnl_mode": "usd",
    # your own guardrails, informational only (src/analyst/guardrails.py): 0 = off
    "guardrails": {"daily_loss_pct": 0.0, "max_trades_day": 0, "spread_warn_pct": 10.0},
}


_WL_CACHE: dict = {}


def load_watchlist() -> dict:
    """The raw catalog file (name kept for backwards compatibility), cached until the file changes."""
    m = INSTRUMENTS_PATH.stat().st_mtime
    if _WL_CACHE.get("m") != m:
        _WL_CACHE.update(m=m, data=yaml.safe_load(INSTRUMENTS_PATH.read_text(encoding="utf-8")))
    return copy.deepcopy(_WL_CACHE["data"])


def _conn_settings() -> dict | None:
    try:
        from src.store.db import kora_connection
        return get_settings(kora_connection())
    except Exception:
        return None


def _symbol_specs() -> dict:
    try:
        from src.store.db import kora_connection, kv_get
        return kv_get(kora_connection(), "symbol_specs", {}) or {}
    except Exception:
        return {}


_DERIV_CACHE: dict = {}


def _deriv_extra(core: list[dict]) -> list[dict]:
    """Every other Deriv market (src/ingest/catalog.py), cached for a minute: the catalogue is read on every request."""
    import time
    if _DERIV_CACHE.get("at", 0) > time.monotonic() - 60 and _DERIV_CACHE.get("n") == len(core):
        return [dict(m, currencies=list(m.get("currencies") or [])) for m in _DERIV_CACHE["items"]]
    try:
        from src.ingest import catalog as DC
        conn = None
        try:
            from src.store.db import kora_connection
            conn = kora_connection()
        except Exception:
            pass
        try:
            items, groups = DC.extra(core, conn), DC.groups(core)
        finally:
            if conn is not None:
                conn.close()
    except Exception:
        items, groups = [], {}
    _DERIV_CACHE.update(at=time.monotonic(), n=len(core), items=items, groups=groups)
    return [dict(m, currencies=list(m.get("currencies") or [])) for m in items]


def catalog(settings: dict | None = None) -> list[dict]:
    specs = _symbol_specs()
    items = []
    core = load_watchlist()["instruments"]
    extra = _deriv_extra(core)
    groups = _DERIV_CACHE.get("groups") or {}
    for m in core + extra:
        s = specs.get(m["code"]) or {}
        m = {**m, "group": m.get("group") or groups.get(m["code"]) or m.get("kind") or "Other"}
        # the broker's own precision (read from MT5) wins over the config default
        items.append({**m, "digits": s["digits"]} if s.get("digits") is not None else dict(m))
    settings = settings if settings is not None else _conn_settings()
    known = {m["code"] for m in items}
    for c in (settings or {}).get("custom_instruments", []) or []:
        if c.get("code") and c["code"] not in known:
            s = specs.get(c["code"]) or {}
            items.append({"kind": "Custom", "digits": 2, "currencies": [], **c, "custom": True,
                          **({"digits": s["digits"]} if s.get("digits") is not None else {})})
    return items


def base_watchlist(settings: dict | None = None) -> list[str]:
    """Your Watchlist itself (not a saved list)."""
    settings = settings if settings is not None else _conn_settings()
    wl = (settings or {}).get("watchlist")
    if wl is None:
        wl = load_watchlist().get("default_watchlist") or [m["code"] for m in load_watchlist()["instruments"]]
    return list(wl)


def active_list(settings: dict | None = None) -> str | None:
    """The name of the saved list Kora is scanning, or None when she scans the Watchlist."""
    settings = settings if settings is not None else _conn_settings()
    name = (settings or {}).get("scan_list")
    return name if name and name in ((settings or {}).get("market_lists") or {}) else None


def watchlist_codes(settings: dict | None = None) -> list[str]:
    """The markets Kora scans, alerts on and briefs you about: your Watchlist, or the saved list you switched to.
    Every other market stays available for charts, history and research."""
    settings = settings if settings is not None else _conn_settings()
    name = active_list(settings)
    if name:
        return list((settings or {}).get("market_lists", {}).get(name) or [])
    return base_watchlist(settings)


scan_codes = watchlist_codes


def instruments(include_disabled: bool = True, settings: dict | None = None) -> list[dict]:
    """include_disabled=True -> the whole catalog (+ custom); False -> watchlist only,
    in watchlist order."""
    settings = settings if settings is not None else _conn_settings()
    items = catalog(settings)
    if include_disabled:
        return items
    by = {m["code"]: m for m in items}
    return [by[c] for c in watchlist_codes(settings) if c in by]


def in_view(settings: dict | None = None, quoted=None) -> list[dict]:
    """The markets the Scanner and Data health list: your core catalogue (config/instruments.yaml and custom ones)
    plus any added Deriv market you put in a list or that has a price. The other ~70 stay one click away on the
    Markets page instead of filling these pages with idle rows."""
    settings = settings if settings is not None else _conn_settings()
    used = set(base_watchlist(settings)) | set(watchlist_codes(settings)) | set(quoted or ())
    for codes in ((settings or {}).get("market_lists") or {}).values():
        used |= set(codes or [])
    return [m for m in catalog(settings) if not m.get("auto") or m["code"] in used]


def by_code() -> dict[str, dict]:
    return {m["code"]: m for m in instruments()}


def get_settings(conn) -> dict:
    from src.store.db import kv_get
    s = copy.deepcopy(DEFAULT_SETTINGS)
    saved = kv_get(conn, "settings", {}) or {}
    for k, v in saved.items():
        if isinstance(v, dict) and isinstance(s.get(k), dict):
            s[k].update(v)
        else:
            s[k] = v
    if "disabled" in saved and saved.get("watchlist") is None:  # migrate the old on/off list
        s["watchlist"] = [m["code"] for m in load_watchlist()["instruments"] if m["code"] not in saved["disabled"]]
    return s
