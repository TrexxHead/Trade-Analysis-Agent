"""Everything on the platform, compact, for Kora's chat and Telegram answers.

The Ask Kora page, the chart chat and the Telegram bot all draw on this, so Kora can answer about any
part of the hub: account (live + demo), positions and her next-step calls, every analysis, your
strategies' live status, the playbook, research by trading style, the journal you fill in, her
evening reports, your habits and today's focus, news - and lower-timeframe reads (M15/M5/M1) for any
instrument you mention.
"""
from __future__ import annotations

import re

from src.store.db import get_trades, kv_get


def mentioned_codes(text: str, limit: int = 2) -> list[str]:
    from src.analyst.config import by_code
    t = (text or "").upper().replace(" ", "")
    alias = {"GOLD": "XAUUSD", "SILVER": "XAGUSD", "VOLATILITY75": "V75", "VIX75": "V75", "BOOM": "BOOM1000", "CRASH": "CRASH1000"}
    out = []
    for code in sorted(by_code(), key=len, reverse=True):
        if code in t and code not in out:
            out.append(code)
    for k, v in alias.items():
        if k in t and v not in out:
            out.append(v)
    return out[:limit]


def wants_ltf(text: str) -> bool:
    return bool(re.search(r"lower time|ltf|\bm1\b|\bm5\b|\bm15\b|1 ?min|5 ?min|15 ?min|small(er)? time|entry trigger|micro", (text or "").lower()))


def platform(conn, question: str | None = None) -> dict:
    from src.analyst import playbook as PB
    from src.analyst import research as RS
    from src.analyst import strategy_watch as SW
    from src.analyst.config import get_settings, watchlist_codes
    from src.analyst.journal import details
    from src.store import accounts as AC
    settings = get_settings(conn)
    wl = watchlist_codes(settings)
    out: dict = {"settings": {k: settings.get(k) for k in ("risk_pct", "max_risk_pct", "min_rr", "appetite")}}
    try:
        out["demo_accounts"] = [{"login": e["login"], "equity": (e.get("account") or {}).get("equity"), "open_positions": len(e["positions"]),
                                 "open_pl": round(e["open_pl"], 2)} for e in AC.extras(conn)]
        watch = kv_get(conn, "position_watch", {}) or {}
        out["position_calls"] = {pid: (w.get("last") or {}) for pid, w in watch.items()}
    except Exception:
        pass
    try:
        ents = PB.entries(conn)
        out["playbook"] = {"live": [f"{e['name']} on {e['code']}" for e in ents if e["status"] == "live"],
                           "closest_to_promotion": [f"{e['name']} on {e['code']}: {e['forward']['n']}/{PB.PROMOTE_N}, {e['forward']['avg_r']:+.2f}R"
                                                    for e in sorted(ents, key=lambda e: -e["forward"]["n"])[:4] if e["forward"]["n"]]}
    except Exception:
        pass
    try:
        store = kv_get(conn, "research")
        out["research_best_by_style"] = {c: {st: f"{r['name']} {r.get('tf')}: {(r.get('oos_stats') or {}).get('expectancy', 0):+.2f}R over "
                                               f"{(r.get('oos_stats') or {}).get('n', 0)} unseen trades{' (PROVEN)' if r.get('promoted') else ' (not proven)'}"
                                          for st, r in RS.best_by_style(store, c).items()} for c in wl}
    except Exception:
        pass
    out["your_strategies_now"] = [f"{e['name']} on {e['code']} {e['tf']}: {e.get('text', '')}"
                                  + (f" | SIGNAL {e['signal']['direction']} at {e['signal']['entry']}" if e.get("signal") else "")
                                  for e in (kv_get(conn, SW.STATE, {}) or {}).values()][:12]
    trades = get_trades(conn)
    out["journal_recent"] = [{"symbol": t["symbol"], "direction": t["direction"], "pnl": t["pnl"], "closed": t["close_time"][:16],
                              "setup": t.get("setup"), "emotion": t.get("emotion"), "notes": (t.get("notes") or "")[:160],
                              **{k: v for k, v in details(t).items() if k != "screenshot"}} for t in trades[-6:]]
    reps = kv_get(conn, "evening_reports", []) or []
    if reps:
        out["last_evening_report"] = {"date": reps[-1]["date"], "text": reps[-1]["text"][:1500]}
    codes = mentioned_codes(question or "")
    if question and (wants_ltf(question) or codes):
        from src.analyst import ltf
        out["lower_timeframes"] = {c: ltf.read(c) for c in (codes or ["XAUUSD"])[:2]}
    return out
