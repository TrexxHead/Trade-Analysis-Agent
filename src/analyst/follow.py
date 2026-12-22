"""Which brief suggestions you actually follow - and whether following them pays.

Every setup a sent brief suggests is recorded here with an id. You log what
you did with one tap (Telegram buttons under the brief, or the Growth page):
took it on live, took it on demo, or skipped it. If you forget, Kora matches
your real trades against the suggestion (same market and direction, opened
while it was valid, near the entry) and logs it for you.

Every suggestion is also forward-tested on the candles that print afterwards,
so the weekly recap can compare the ones you took with the ones you skipped -
the honest measure of whether your filtering adds or costs money.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from src.store.db import kv_get, kv_set

KEY = "brief_suggestions"
KEEP = 600
ACTIONS = {"l": "live", "d": "demo", "s": "skip"}
LABEL = {"live": "took it on live", "demo": "took it on demo", "skip": "skipped it"}
MATCH_HOURS = 12           # a trade opened within this long after the brief can be the suggestion
MATCH_STOP_FRAC = 0.6      # ...and its open price within this fraction of the stop distance of the entry


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sid(at: str, code: str, direction: str, entry: float) -> str:
    return hashlib.sha1(f"{at[:13]}|{code}|{direction}|{entry}".encode()).hexdigest()[:8]


def record(conn, kind: str, items: list[dict], now: datetime | None = None) -> list[dict]:
    """Store the suggestions of a brief that was just sent. Returns them with their ids."""
    at = (now or _now()).astimezone(timezone.utc).isoformat(timespec="seconds")
    rows = kv_get(conn, KEY, []) or []
    have = {r["id"] for r in rows}
    out = []
    for it in items:
        sid = _sid(at, it["code"], it["direction"], it["entry"])
        row = {"id": sid, "at": at, "brief": kind, "account": it.get("account", "live"), "code": it["code"],
               "setup": it.get("setup"), "setup_name": it.get("setup_name"), "direction": it["direction"],
               "entry_type": it.get("entry_type", "limit"), "entry": it["entry"], "stop": it["stop"], "tp1": it["tp1"],
               "tf": it.get("tf", "H1"), "response": None, "responded_at": None, "auto": False,
               "status": None, "r": None}
        if sid not in have:
            rows.append(row)
            have.add(sid)
        out.append(row)
    kv_set(conn, KEY, rows[-KEEP:])
    return out


def respond(conn, sid: str, action: str) -> dict | None:
    """Log what you did with suggestion `sid`: 'live' / 'demo' / 'skip' (or l/d/s)."""
    action = ACTIONS.get(action, action)
    if action not in LABEL:
        return None
    rows = kv_get(conn, KEY, []) or []
    hit = None
    for r in rows:
        if r["id"] == sid:
            r.update(response=action, responded_at=_now().isoformat(timespec="seconds"), auto=False)
            hit = r
    if hit:
        kv_set(conn, KEY, rows)
    return hit


def _dt(s: str) -> datetime:
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def auto_match(conn, trades: list[dict], positions: list[dict] | None = None) -> int:
    """Log suggestions you didn't tap on but clearly traded."""
    from src.analyst.config import by_code
    from src.store import accounts as AC
    rows = kv_get(conn, KEY, []) or []
    open_ = [r for r in rows if not r.get("response")]
    if not open_:
        return 0
    cat, reg = by_code(), AC.registry(conn)
    pool = [{"symbol": t.get("symbol"), "direction": t.get("direction"), "open_time": t.get("open_time"),
             "open_price": t.get("open_price"), "account_id": t.get("account_id")} for t in trades]
    pool += [{"symbol": p.get("symbol"), "code": p.get("code"), "direction": p.get("direction"), "open_time": p.get("open_time"),
              "open_price": p.get("open_price"), "account_id": p.get("account"), "kind": p.get("acct_kind")} for p in positions or []]
    n = 0
    for r in open_:
        sym = (cat.get(r["code"]) or {}).get("symbol", r["code"])
        at = _dt(r["at"])
        risk = abs(r["entry"] - r["stop"]) or 1e-12
        for t in pool:
            if t.get("code") not in (None, r["code"]) or (t.get("code") is None and t.get("symbol") not in (sym, r["code"])):
                continue
            d = "long" if str(t.get("direction", "")).lower() in ("buy", "long") else "short"
            if d != r["direction"] or not t.get("open_time") or t.get("open_price") is None:
                continue
            try:
                dt = _dt(t["open_time"]) - at
            except ValueError:
                continue
            if timedelta(0) <= dt <= timedelta(hours=MATCH_HOURS) and abs(t["open_price"] - r["entry"]) <= MATCH_STOP_FRAC * risk:
                kind = t.get("kind") or AC.kind(reg, t.get("account_id"))
                r.update(response="demo" if kind == "demo" else "live", responded_at=t["open_time"], auto=True)
                n += 1
                break
    if n:
        kv_set(conn, KEY, rows)
    return n


def resolve(conn, candles_by_code: dict) -> int:
    """Forward-test unresolved suggestions on the H1 candles printed since (same rules as Kora's plans)."""
    from src.analyst.calibration import resolve_plan
    rows = kv_get(conn, KEY, []) or []
    n = 0
    for r in rows:
        if r.get("status"):
            continue
        h1 = ((candles_by_code or {}).get(r["code"]) or {}).get("H1")
        if not h1:
            continue
        res = resolve_plan(h1, r["at"], r)
        if res:
            r["status"], r["r"] = res
            n += 1
    if n:
        kv_set(conn, KEY, rows)
    return n


def stats(conn, since: str | None = None) -> dict:
    rows = [r for r in kv_get(conn, KEY, []) or [] if not since or r["at"] >= since]
    live = [r for r in rows if r.get("account") == "live"]

    def avg(rs):
        xs = [r["r"] for r in rs if r.get("r") is not None]
        return (round(sum(xs) / len(xs), 2), len(xs)) if xs else (None, 0)
    taken = [r for r in rows if r.get("response") in ("live", "demo")]
    skipped = [r for r in rows if r.get("response") == "skip" or (not r.get("response") and r.get("status"))]
    return {"n": len(rows), "live_n": len(live),
            "took_live": sum(1 for r in rows if r.get("response") == "live"),
            "took_demo": sum(1 for r in rows if r.get("response") == "demo"),
            "skipped": sum(1 for r in rows if r.get("response") == "skip"),
            "unanswered": sum(1 for r in rows if not r.get("response")),
            "auto": sum(1 for r in rows if r.get("auto")),
            "taken_avg": avg(taken), "skipped_avg": avg(skipped)}


def summary(st: dict) -> str | None:
    if not st["n"]:
        return None
    s = (f"{st['n']} suggestions: you took {st['took_live']} on live and {st['took_demo']} on demo, "
         f"skipped {st['skipped']}" + (f", {st['unanswered']} unanswered" if st["unanswered"] else "") + ".")
    (ta, tn), (sa, sn) = st["taken_avg"], st["skipped_avg"]
    if ta is not None and sa is not None and tn >= 3 and sn >= 3:
        verdict = ("your filter is adding value" if ta > sa + 0.1 else
                   "you're leaving the better ones on the table" if sa > ta + 0.1 else "your picks and skips did about the same")
        s += f" Taken ones: {ta:+.2f}R avg ({tn}); skipped would have done {sa:+.2f}R ({sn}) - {verdict}."
    return s


def recent(conn, limit: int = 20) -> list[dict]:
    return list(reversed((kv_get(conn, KEY, []) or [])[-limit:]))


def keyboard(rows: list[dict]) -> dict | None:
    """Telegram inline keyboard: one row per suggestion - live / demo / skip."""
    if not rows:
        return None
    kb = []
    for r in rows[:8]:
        tag = f"{r['code']} {'BUY' if r['direction'] == 'long' else 'SELL'}"
        kb.append([{"text": f"✅ {tag} live", "callback_data": f"f:{r['id']}:l"},
                   {"text": "🧪 demo", "callback_data": f"f:{r['id']}:d"},
                   {"text": "✖ skip", "callback_data": f"f:{r['id']}:s"}])
    return {"inline_keyboard": kb}


def mark_keyboard(markup: dict, sid: str, action: str) -> dict:
    """The same keyboard with the answered row collapsed into a confirmation."""
    out = []
    for row in (markup or {}).get("inline_keyboard", []):
        if any(str(b.get("callback_data", "")).startswith(f"f:{sid}:") for b in row):
            tag = row[0]["text"].replace("✅ ", "").replace(" live", "")
            out.append([{"text": f"✓ {tag}: {LABEL[action]} (tap to change)", "callback_data": f"f:{sid}:u"}])
        else:
            out.append(row)
    return {"inline_keyboard": out}


def undo_keyboard(markup: dict, sid: str, code_dir: str) -> dict:
    out = []
    for row in (markup or {}).get("inline_keyboard", []):
        if any(str(b.get("callback_data", "")).startswith(f"f:{sid}:") for b in row):
            out.append([{"text": f"✅ {code_dir} live", "callback_data": f"f:{sid}:l"},
                        {"text": "🧪 demo", "callback_data": f"f:{sid}:d"},
                        {"text": "✖ skip", "callback_data": f"f:{sid}:s"}])
        else:
            out.append(row)
    return {"inline_keyboard": out}


def by_id(conn, sid: str) -> dict | None:
    return next((r for r in kv_get(conn, KEY, []) or [] if r["id"] == sid), None)
