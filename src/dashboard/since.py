"""'Since you last looked': what changed on the platform between your last visit and now.

Built only from records Kora already keeps (analyses, plans, trades, line alerts, the lab log, incidents,
feedback, Atlas reviews). Nothing is estimated: an item appears only if a row changed in that window. Read-only.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

MAX_WINDOW = timedelta(days=14)          # older visits are treated as 14 days ago, so the query stays light
MAX_ITEMS = 14


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat()


def _table(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _price_bias_at(conn, code: str, t: str) -> tuple[float | None, str | None]:
    r = conn.execute("SELECT report_json FROM analyses WHERE code=? AND created_at <= ? ORDER BY created_at DESC LIMIT 1",
                     (code, t)).fetchone()
    if not r:
        return None, None
    try:
        d = json.loads(r[0])
    except (TypeError, ValueError):
        return None, None
    return d.get("price"), d.get("bias")


def digest(conn, since: datetime, now: datetime | None = None, codes: list[str] | None = None) -> dict:
    """Items changed in (since, now], most important first. `codes` is the scan list (for moves and bias flips)."""
    now = now or datetime.now(timezone.utc)
    clipped = since < now - MAX_WINDOW
    since = max(since, now - MAX_WINDOW)
    s, n = _iso(since), _iso(now)
    items: list[dict] = []

    def add(kind, rank, text, href=None, tone="m", at=None):
        items.append({"kind": kind, "rank": rank, "text": text, "href": href, "tone": tone, "at": at})

    # 1. your own trades that closed
    rows = conn.execute("SELECT symbol, direction, pnl, close_time FROM trades WHERE close_time > ? AND close_time <= ? "
                        "ORDER BY close_time DESC LIMIT 20", (s, n)).fetchall()
    if rows:
        tot = sum((r[2] or 0) for r in rows)
        add("trades", 1, f"{len(rows)} trade{'s' if len(rows) != 1 else ''} closed, {'+' if tot >= 0 else '−'}${abs(tot):,.2f} in total",
            "/journal", "g" if tot >= 0 else "r", rows[0][3])

    # 2. Kora's plans that resolved against real candles (her forward record)
    if _table(conn, "kora_plans"):
        res = conn.execute("SELECT code, setup_name, setup, direction, status, result_r, resolved_at FROM kora_plans "
                           "WHERE resolved_at > ? AND resolved_at <= ? ORDER BY resolved_at DESC LIMIT 30", (s, n)).fetchall()
        for r in res[:4]:
            rr = r[5]
            tone = "g" if (rr or 0) > 0 else "r" if (rr or 0) < 0 else "m"
            word = {"won": "hit its target", "lost": "was stopped", "expired": "timed out", "not_filled": "never filled"}.get(r[4], r[4])
            add("plan", 2, f"{r[0]} {r[3]} · {r[1] or r[2]} {word}" + (f" ({rr:+.2f}R)" if rr is not None else ""),
                f"/kora/{r[0]}", tone, r[6])
        if len(res) > 4:
            tot = sum((r[5] or 0) for r in res)
            add("plan", 2, f"{len(res)} of Kora's plans resolved in all, {tot:+.2f}R together", "/kora#track", "m", res[0][6])
        new = conn.execute("SELECT COUNT(*) FROM kora_plans WHERE created_at > ? AND created_at <= ?", (s, n)).fetchone()[0]
        if new:
            add("plan", 5, f"{new} new A/B plan{'s' if new != 1 else ''} logged for forward tracking", "/kora", "m")

    # 3. your line alerts that fired
    from src.store.db import kv_get
    for a in (kv_get(conn, "line_alerts", []) or []):
        if a.get("status") == "fired" and s < (a.get("ended_at") or "") <= n:
            add("alert", 1, f"Your line alert on {a.get('code')} fired at {a.get('fired_price') or a.get('price')}",
                f"/charts?code={a.get('code')}", "a", a.get("ended_at"))

    # 4. watched markets: bias flips and the biggest moves
    flips, moves = [], []
    for code in (codes or [])[:12]:
        p0, b0 = _price_bias_at(conn, code, s)
        p1, b1 = _price_bias_at(conn, code, n)
        if b0 and b1 and b0 != b1:
            flips.append((code, b0, b1))
        if p0 and p1:
            moves.append((code, (p1 - p0) / p0 * 100))
    for code, b0, b1 in flips[:3]:
        add("bias", 3, f"{code} turned {b1} (was {b0})", f"/charts?code={code}", "g" if b1 == "Bullish" else "r" if b1 == "Bearish" else "m")
    moves.sort(key=lambda m: -abs(m[1]))
    big = [m for m in moves if abs(m[1]) >= 0.2][:3]
    if big:
        add("move", 4, "Biggest moves: " + " · ".join(f"{c} {v:+.2f}%" for c, v in big), "/scanner", "m")

    # 5. the lab: births, graduations, retirements
    log = kv_get(conn, "autopilot", {}) or {}
    for run in (log.get("runs") or []):
        if s < (run.get("at") or "") <= n:
            for key, word, tone in (("born", "born", "g"), ("graduated", "graduated", "g"), ("retired", "retired", "m")):
                names = run.get(key) or []
                if isinstance(names, list) and names:
                    add("lab", 3, f"Lab: {len(names)} strategy {word}: " + ", ".join(str(x.get('label') if isinstance(x, dict) else x)[:40] for x in names[:2]),
                        "/playbook", tone, run.get("at"))

    # 6. Atlas reviews, incidents, feedback changes
    if _table(conn, "agent_reviews"):
        k = conn.execute("SELECT COUNT(*), SUM(would_veto) FROM agent_reviews WHERE at > ? AND at <= ?", (s, n)).fetchone()
        if k and k[0]:
            add("atlas", 5, f"Atlas reviewed {k[0]} setup{'s' if k[0] != 1 else ''}" + (f", would have objected to {int(k[1])}" if k[1] else ""), "/agents", "m")
    if _table(conn, "gov_incidents"):
        k = conn.execute("SELECT COUNT(*), SUM(resolved_at IS NULL) FROM gov_incidents WHERE detected_at > ? AND detected_at <= ?", (s, n)).fetchone()
        if k and k[0]:
            add("incident", 4, f"{k[0]} data incident{'s' if k[0] != 1 else ''} recorded" + (f", {int(k[1])} still open" if k[1] else ", all resolved"),
                "/data", "a" if k[1] else "m")
    if _table(conn, "fb_items"):
        k = conn.execute("SELECT COUNT(*) FROM fb_items WHERE updated_at > ? AND updated_at <= ? AND updated_at != created_at", (s, n)).fetchone()
        if k and k[0]:
            add("feedback", 6, f"{k[0]} of your feedback notes moved on", "/knowledge", "m")

    items.sort(key=lambda i: (i["rank"], -(datetime.fromisoformat(i["at"]).timestamp() if i.get("at") else 0)))
    return {"since": s, "now": n, "clipped": clipped, "items": items[:MAX_ITEMS], "more": max(0, len(items) - MAX_ITEMS)}
