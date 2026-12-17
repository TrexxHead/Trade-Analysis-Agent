"""Your playbook: which setups are LIVE (traded and alerted), which are in
TRAINING (tracked silently on paper so Kora keeps learning) and which are OFF.

Kora keeps learning from everything in training - her forward tests don't
need you to place a trade - but only LIVE setups reach your phone. Setups move
between the two by numbers agreed in advance, and Kora only ever SUGGESTS a
move; you approve it.

    promote  : >= 30 forward results, average >= +0.15R
    demote   : negative after >= 20 forward results, or 6 losses in a row
"""
from __future__ import annotations

from datetime import datetime, timezone

from src.store.db import kv_get, kv_set, list_plans

KEY = "playbook"
PROMOTE_N, PROMOTE_R = 30, 0.15
DEMOTE_N, DEMOTE_STREAK = 20, 6
STATUSES = ("live", "training", "off")


def setup_key(cand: dict) -> str:
    if cand.get("source") == "mine" and cand.get("strategy_id"):
        return f"my:{cand['strategy_id']}"
    return str(cand.get("setup") or "")


def _key(setup: str, code: str) -> str:
    return f"{setup}|{code}"


def _store(conn) -> dict:
    return kv_get(conn, KEY, {}) or {}


def status(conn, setup: str, code: str, store: dict | None = None) -> str:
    """live / training / off. Anything you haven't decided on uses Kora's proposal."""
    st = store if store is not None else _store(conn)
    e = (st.get("entries") or {}).get(_key(setup, code))
    if e:
        return e["status"]
    return proposal(conn, setup, code)


def is_live(conn, cand: dict, code: str, store: dict | None = None) -> bool:
    return status(conn, setup_key(cand), code, store) == "live"


def set_status(conn, setup: str, code: str, new: str, by: str = "you") -> None:
    if new not in STATUSES:
        raise ValueError(new)
    st = _store(conn)
    st.setdefault("entries", {})[_key(setup, code)] = {"status": new, "since": datetime.now(timezone.utc).isoformat(), "by": by}
    kv_set(conn, KEY, st)


# ------------------------------------------------------------------ evidence
def forward(conn, setup: str, code: str, plans: list | None = None, sigs: list | None = None) -> dict:
    """Forward-test results for one setup on one instrument (Kora plans + your strategy signals)."""
    rs, outcomes = [], []
    for p in (plans if plans is not None else list_plans(conn, code, limit=5000)):
        if p["setup"] == setup or (setup.startswith("my:") and p["setup"].startswith(setup)):
            if p["status"] in ("won", "lost", "expired") and p.get("result_r") is not None:
                rs.append(p["result_r"])
                outcomes.append((p.get("resolved_at") or p["created_at"], p["id"], p["status"]))
    if setup.startswith("my:"):
        from src.analyst import strategy_watch as SW
        for s in (sigs if sigs is not None else kv_get(conn, SW.SIGNALS, []) or []):
            if f"my:{s['strategy']}" == setup and s["code"] == code and s["status"] in ("won", "lost", "expired") and s.get("r") is not None:
                rs.append(s["r"])
                outcomes.append((s.get("resolved_at") or s["created_at"], 0, s["status"]))
    outcomes.sort()
    streak = 0
    for _, _i, o in reversed(outcomes):
        if o != "lost":
            break
        streak += 1
    out = {"n": len(rs), "won": sum(1 for *_x, o in outcomes if o == "won"), "avg_r": sum(rs) / len(rs) if rs else 0.0,
           "loss_streak": streak}
    if setup.startswith("my:kora_"):
        # Kora-made: her autopilot re-tests it on every candle printed since its birth. Live-scan signals are a
        # subset of the same candles, so take whichever record is larger rather than adding them.
        from src.analyst import autopilot as AP
        ks = AP.by_id(conn).get(setup[3:]) or {}
        f = ks.get("forward") or {}
        if ks.get("code") == code and f.get("n", 0) > out["n"]:
            out = {"n": f["n"], "won": f.get("won", 0), "avg_r": f.get("avg_r", 0.0), "loss_streak": f.get("loss_streak", 0)}
    return out


def research_row(conn, setup: str, code: str, store: dict | None = None) -> dict | None:
    if not setup.startswith("res:"):
        return None
    pid = setup[4:]
    rows = (((store if store is not None else kv_get(conn, "research") or {}).get("instruments") or {}).get(code) or {}).get("rows") or []
    return next((r for r in rows if r["preset"] == pid), None)


def proposal(conn, setup: str, code: str) -> str:
    """Kora's default before you decide: only what's PROVEN is live."""
    r = research_row(conn, setup, code)
    if r is not None:
        return "live" if r.get("promoted") else "training"
    f = forward(conn, setup, code)
    if f["n"] >= PROMOTE_N and f["avg_r"] >= PROMOTE_R:
        return "live"
    return "training"


def suggestions(conn, ents: list[dict] | None = None) -> list[dict]:
    """Moves Kora recommends based on the agreed numbers. You approve each one."""
    out = []
    for e in (ents if ents is not None else entries(conn)):
        f, cur = e["forward"], e["status"]
        if cur == "training" and f["n"] >= PROMOTE_N and f["avg_r"] >= PROMOTE_R:
            out.append({**e, "to": "live", "why": f"{f['n']} forward results at {f['avg_r']:+.2f}R avg - it has earned live status."})
        elif cur == "live" and f["n"] >= DEMOTE_N and f["avg_r"] < 0:
            out.append({**e, "to": "training", "why": f"negative live: {f['avg_r']:+.2f}R over {f['n']} results."})
        elif cur == "live" and f["loss_streak"] >= DEMOTE_STREAK:
            out.append({**e, "to": "training", "why": f"{f['loss_streak']} losses in a row - pause and re-check."})
        elif cur == "training" and (r := (e.get("row") if "row" in e else research_row(conn, e["setup"], e["code"]))) and r.get("promoted"):
            out.append({**e, "to": "live", "why": f"passed out-of-sample research ({r.get('confidence') or 0:.0f}% confidence)."})
    return out


# ------------------------------------------------------------------ the whole board
def entries(conn) -> list[dict]:
    """Every setup Kora knows about, per instrument, with status and evidence."""
    from src.analyst import library as L
    from src.analyst import strategies as ST
    from src.analyst.config import get_settings, watchlist_codes
    from src.analyst.setups import SETUP_NAMES
    settings = get_settings(conn)
    wl = watchlist_codes(settings)
    store = _store(conn)
    research = kv_get(conn, "research") or {}
    out = []
    from src.analyst import strategy_watch as SW
    allplans = list_plans(conn, limit=20000)
    by_code_plans: dict = {}
    for p in allplans:
        by_code_plans.setdefault(p["code"], []).append(p)
    sigs = kv_get(conn, SW.SIGNALS, []) or []
    from src.analyst import autopilot as AP
    kora_made = AP.strategies(conn)

    def add(setup, code, name, kind, style, evidence):
        f = forward(conn, setup, code, by_code_plans.get(code, []), sigs)
        e = (store.get("entries") or {}).get(_key(setup, code))
        r = research_row(conn, setup, code, research) if setup.startswith("res:") else None
        prop = ("live" if r and r.get("promoted") else "training") if r is not None else \
            ("live" if f["n"] >= PROMOTE_N and f["avg_r"] >= PROMOTE_R else "training")
        out.append({"setup": setup, "code": code, "name": name, "kind": kind, "style": style, "evidence": evidence, "row": r,
                    "status": e["status"] if e else prop, "decided": bool(e), "forward": f,
                    "progress": min(1.0, f["n"] / PROMOTE_N)})

    for code in wl:
        for sid, name in SETUP_NAMES.items():
            add(sid, code, name, "Kora", "intraday", "Kora's built-in setup; no out-of-sample proof yet")
        for r in ((research.get("instruments") or {}).get(code) or {}).get("rows") or []:
            if r.get("status") != "tested":
                continue
            o = r.get("oos_stats") or {}
            ev = (f"Passed research: {o.get('expectancy', 0):+.2f}R over {o.get('n', 0)} unseen trades ({r.get('confidence') or 0:.0f}%)"
                  if r.get("promoted") else f"Research: {o.get('expectancy', 0):+.2f}R over {o.get('n', 0)} unseen trades, not proven")
            add(f"res:{r['preset']}", code, r["name"], "Research", r.get("style") or L.style_of_tf(r.get("tf", "H1")), ev)
        for st in ST.saved(settings):
            if not st.get("instruments") or code in st["instruments"]:
                add(f"my:{st['id']}", code, st["name"], "Yours", L.style_of_tf(st["params"].get("entry_tf", "M15")), st.get("notes") or "Your strategy")
        for st in kora_made:
            if code in st["instruments"]:
                add(f"my:{st['id']}", code, st["name"], "Kora-made", L.style_of_tf(st["params"].get("entry_tf", "H1")), st.get("notes") or "")
    order = {"live": 0, "training": 1, "off": 2}
    out.sort(key=lambda e: (e["code"], order[e["status"]], -e["forward"]["n"]))
    return out


def apply_proposal(conn) -> int:
    """Set every undecided entry to Kora's proposal explicitly (so you can see and change it)."""
    st = _store(conn)
    ent = st.setdefault("entries", {})
    n = 0
    for e in entries(conn):
        k = _key(e["setup"], e["code"])
        if k not in ent:
            ent[k] = {"status": e["status"], "since": datetime.now(timezone.utc).isoformat(), "by": "kora"}
            n += 1
    st["proposed_at"] = datetime.now(timezone.utc).isoformat()
    kv_set(conn, KEY, st)
    return n
