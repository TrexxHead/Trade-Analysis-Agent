"""Ranked search for the command palette (Ctrl+K or "/").

Typing "XAU" must put XAUUSD first, not some other ticker that happens to contain the letters. The order is:
exact code, then a known alias ("gold" means XAUUSD, not GOLDIDX), then code prefix, then a word of the name starting with
what you typed, then any other match. Within a tier your favourites (the active list and the Watchlist) and
your recent markets come first, then shorter codes. Pages and strategies match too, below markets of the
same strength. Each market row says where its prices come from and whether a live price is in right now,
so nothing looks available when it isn't.
"""
from __future__ import annotations

import re

ALIASES = {
    "gold": "XAUUSD", "xau": "XAUUSD", "silver": "XAGUSD", "xag": "XAGUSD", "platinum": "XPTUSD", "palladium": "XPDUSD",
    "dow": "US30", "us30": "US30", "nasdaq": "NAS100", "nas": "NAS100", "us100": "NAS100", "sp500": "US500", "spx": "US500",
    "bitcoin": "BTCUSD", "btc": "BTCUSD", "ethereum": "ETHUSD", "eth": "ETHUSD", "fiber": "EURUSD", "cable": "GBPUSD",
    "gopher": "USDJPY", "dxy": "USDIDX", "dollar": "USDIDX",
}
KIND_LABEL = {"instrument": "Market", "page": "Page", "strategy": "Strategy", "action": "Action"}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _words(s: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", (s or "").lower()) if w]


def score(q: str, code: str, name: str, alias_hit: bool = False) -> int:
    """0 = no match. Higher is better. Pure, so the ranking is testable."""
    nq, nc, nn = _norm(q), _norm(code), _norm(name)
    if not nq:
        return 0
    if nc == nq:
        return 1000
    if alias_hit:                      # a word you meant as a name ("gold") beats tickers that merely start with it (GOLDIDX)
        return 850
    if nc.startswith(nq):
        return 800 - min(100, len(nc) - len(nq))
    words = _words(name)
    if any(w.startswith(nq) for w in words) or nn.startswith(nq):
        return 500
    # "vol 75", "volatility75": every typed token starts some word, or the squashed name contains the query
    toks = _words(q)
    if len(toks) > 1 and all(any(w.startswith(t) for w in words) or t in nc for t in toks):
        return 450
    if nq in nc:
        return 400
    if nq in nn:
        return 300
    return 0


def rank(q: str, markets: list[dict], pages: list[dict], favourites: set[str] | None = None,
         recents: list[str] | None = None, quoted: set[str] | None = None, limit: int = 12) -> list[dict]:
    favourites, recents, quoted = favourites or set(), recents or [], quoted or set()
    rec_pos = {c: i for i, c in enumerate(recents)}
    alias_code = ALIASES.get(_norm(q))
    out = []
    for m in markets:
        s = score(q, m["code"], m.get("name") or "", alias_hit=alias_code == m["code"])
        if s <= 0:
            continue
        s += 5 if alias_code == m["code"] else 0        # "xau" -> XAUUSD ahead of any other XAU... code
        boost = (60 if m["code"] in favourites else 0) + (40 - min(39, rec_pos[m["code"]] * 4) if m["code"] in rec_pos else 0)
        out.append({"kind": "instrument", "label": m["code"], "sub": m.get("name") or "", "group": m.get("kind") or m.get("group") or "",
                    "href": f"/charts?code={m['code']}", "alt_href": f"/kora/{m['code']}",
                    "fav": m["code"] in favourites, "live": m["code"] in quoted,
                    "source": "Deriv · MT5" if m.get("deriv_symbol") else "MT5", "_s": s + boost, "_len": len(m["code"])})
    for p in pages:
        s = score(q, p["label"], p.get("sub") or "")
        if s <= 0:
            continue
        out.append({**p, "kind": p.get("kind") or "page", "_s": s - 150, "_len": len(p["label"])})
    out.sort(key=lambda r: (-r["_s"], r["_len"], r["label"]))
    for r in out:
        r["kind_label"] = KIND_LABEL.get(r["kind"], r["kind"].title())
        r.pop("_s", None), r.pop("_len", None)
    return out[:limit]
