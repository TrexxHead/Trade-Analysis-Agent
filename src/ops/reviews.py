"""Review cadences (S7.09): daily, weekly, monthly and quarterly checks run on Kora's own data.

Each cadence records its last successful run, next due date, owner and what happens on failure (kv `ops_reviews`).
Automatic checks raise an incident when they fail (kind "review", visible on Today and Data health). Checks that need
a person are listed as "needs you" and never pretend to have been done. Nothing here changes a decision, a strategy,
a risk setting or an order: it only reports.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

KEY = "ops_reviews"
CADENCES = {
    "daily": {"every": timedelta(days=1), "owner": "Kora (automatic)",
              "on_failure": "opens an incident shown on Today and Data health; fixes are yours"},
    "weekly": {"every": timedelta(days=7), "owner": "you, on your Sunday audit (Kora prepares it)",
               "on_failure": "listed in the weekly recap and on Data health"},
    "monthly": {"every": timedelta(days=30), "owner": "you (Kora checks what it can see)",
                "on_failure": "incident for an overdue restore drill; the rest is listed for you"},
    "quarterly": {"every": timedelta(days=91), "owner": "you",
                  "on_failure": "listed for you with a proposal; nothing is removed automatically"},
}
NOT_CONFIGURED = [
    "Restoring a backup into an isolated folder needs your PC: run py -3.13 scripts/backup_kora.py --drill (Kora checks its age).",
    "Reviewing who can reach the dashboard (Tailscale devices, password) is a person's job: Kora only checks a password is set.",
    "Offsite backup copies are checked only when KORA_BACKUP_OFFSITE_DIR is set.",
]


def _now(now=None) -> datetime:
    return now or datetime.now(timezone.utc)


def _age_h(iso: str | None, t: datetime) -> float | None:
    if not iso:
        return None
    try:
        d = datetime.fromisoformat(iso)
        d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        return (t - d).total_seconds() / 3600
    except ValueError:
        return None


def _r(key: str, ok, detail: str, action: str = "", auto: bool = True) -> dict:
    """ok: True / False / None (None = can't be judged from the data Kora has)."""
    return {"check": key, "ok": ok, "detail": detail, "action": action, "auto": auto}


# ---------------------------------------------------------------- daily
def daily(conn, t: datetime) -> list[dict]:
    from src.analyst.config import get_settings
    from src.store.db import kv_get
    out = []
    try:
        from src.governance import registry as RG
        inc = [i for i in RG.incidents(conn, limit=200) if (_age_h(i.get("started_at"), t) or 1e9) <= 24
               and any(w in (i.get("kind") or "") for w in ("gap", "feed", "quality", "stale"))]
        out.append(_r("feed_gaps", not inc, f"{len(inc)} feed or data gap(s) in the last 24 h",
                      "check the MT5 terminal and the feed on Data health" if inc else ""))
    except Exception as e:
        out.append(_r("feed_gaps", None, f"couldn't read incidents: {e}"))
    lc = kv_get(conn, "last_cycle") or {}
    interval = int(get_settings(conn).get("interval_minutes", 15))
    age = _age_h(lc.get("at"), t)
    out.append(_r("scan_lag", age is not None and age * 60 <= 3 * interval,
                  "no scan recorded yet" if age is None else f"last scan {age * 60:.0f} min ago (every {interval} min)",
                  "start Kora: py -3.13 scripts/run_kora.py" if age is None or age * 60 > 3 * interval else ""))
    errs = lc.get("errors") or []
    out.append(_r("failed_workers", not errs, f"{len(errs)} error(s) in the last scan" + (f": {str(errs[0])[:120]}" if errs else ""),
                  "see kora.log on your PC" if errs else ""))
    try:
        from src.feedback import outbox as FO
        fb = FO.health(conn, t)
        bad = [f"{k}: {v.get('dead', 0)} failed" for k, v in (fb.get("destinations") or {}).items() if v.get("dead")]
        stale = [k for k, v in (fb.get("destinations") or {}).items()
                 if v.get("pending") and (v.get("oldest_min") or 0) > 24 * 60]
        if not fb.get("enabled"):
            out.append(_r("overdue_sync", None, "feedback mirrors are off (waiting for your approval)"))
        else:
            out.append(_r("overdue_sync", not bad and not stale, "; ".join(bad + [f"{k}: queued over 24 h" for k in stale]) or "mirrors up to date",
                          "replay failed items on the Feedback page" if bad or stale else ""))
    except Exception as e:
        out.append(_r("overdue_sync", None, f"couldn't read the outbox: {e}"))
    acct_age = _age_h((kv_get(conn, "account_seen") or {}).get("at"), t)
    out.append(_r("account_sync", acct_age is not None and acct_age <= 24,
                  "no account data yet" if acct_age is None else f"account figures {acct_age:.1f} h old",
                  "open the MT5 terminal on your PC" if acct_age is None or acct_age > 24 else ""))
    try:
        from src.ops import backup
        b = backup.status()
        out.append(_r("backup_age", b.get("age_h") is not None and b["age_h"] <= 26,
                      "no backup yet" if b.get("age_h") is None else f"newest backup {b['age_h']:.1f} h old",
                      "run py -3.13 scripts/backup_kora.py --now" if b.get("age_h") is None or b["age_h"] > 26 else ""))
    except Exception as e:
        out.append(_r("backup_age", None, f"couldn't read backups: {e}"))
    try:
        from src.agents import budget as BU
        s = get_settings(conn)
        u, c = BU.usage(conn, t), BU.caps(s)
        from src.analyst import llm
        lu = llm.usage(conn, t)
        lb = s.get("llm_budget") or {}
        over = u["month_usd"] > c["monthly_usd"] or (lb.get("monthly_tokens") and lu["month"]["tokens"] > lb["monthly_tokens"])
        out.append(_r("spend", not over, f"Atlas ${u['month_usd']:.3f} of ${c['monthly_usd']:.2f} this month; "
                                         f"Claude {lu['month']['tokens']:,} tokens, {lu['month']['calls']} calls this month",
                      "lower the caps in Settings or check for repeated calls" if over else ""))
    except Exception as e:
        out.append(_r("spend", None, f"couldn't read spend: {e}"))
    return out


# ---------------------------------------------------------------- weekly
def weekly(conn, t: datetime) -> list[dict]:
    out = []
    try:
        from src.governance import registry as RG
        allinc = RG.incidents(conn, limit=500)
        old = [i for i in allinc if not i.get("resolved_at") and (_age_h(i.get("started_at"), t) or 0) > 24 * 7]
        out.append(_r("unresolved_blockers", not old, f"{len(old)} incident(s) open for over a week", "triage them on Data health" if old else "",
                      auto=False))
        recent = [i for i in allinc if (_age_h(i.get("started_at"), t) or 1e9) <= 24 * 7]
        keys: dict = {}
        for i in recent:
            keys[(i["kind"], i["key"])] = keys.get((i["kind"], i["key"]), 0) + 1
        rep = [f"{k[0]} {k[1]} ×{n}" for k, n in keys.items() if n >= 3]
        out.append(_r("repeated_failures", not rep, "; ".join(rep) or "no failure repeated 3+ times this week",
                      "find the root cause, not the symptom" if rep else "", auto=False))
    except Exception as e:
        out.append(_r("unresolved_blockers", None, f"couldn't read incidents: {e}", auto=False))
    try:
        n_inv = conn.execute("SELECT COUNT(*) FROM exec_investigations WHERE kind = 'open'").fetchone()[0] - \
            conn.execute("SELECT COUNT(*) FROM exec_investigations WHERE kind = 'close'").fetchone()[0]
        out.append(_r("cost_model_drift", n_inv <= 0, f"{max(0, n_inv)} open cost investigation(s)",
                      "review them under Execution quality on Data health" if n_inv > 0 else "", auto=False))
    except Exception:
        out.append(_r("cost_model_drift", None, "no execution ledger yet", auto=False))
    try:
        from src.feedback import store as FS
        new = [x for x in FS.items(conn, "new", limit=500) if (_age_h(x["created_at"], t) or 0) > 24 * 7]
        out.append(_r("feedback", not new, f"{len(new)} note(s) untriaged for over a week", "triage on the Feedback page" if new else "",
                      auto=False))
    except Exception as e:
        out.append(_r("feedback", None, f"couldn't read feedback: {e}", auto=False))
    try:
        from src.agents import evaluation as EV
        m = EV.metrics(conn)
        out.append(_r("agent_performance", None if m["weighted"]["n"] < EV.MIN_ADJUDICATED else
                      not str(m["verdict"]).startswith("Atlas raises more"), m["verdict"],
                      "blind-check a few reviews on the Agents page" if m["weighted"]["n"] < EV.MIN_ADJUDICATED else "", auto=False))
    except Exception as e:
        out.append(_r("agent_performance", None, f"couldn't measure Atlas: {e}", auto=False))
    try:
        from src.governance import protect as PR
        due = [c["name"] for c in PR.candidates_view(conn, now=t) if c["review_due"]]
        out.append(_r("research_reviews_due", not due, ("due: " + ", ".join(due[:5])) if due else "no registered review date has arrived",
                      "review only these, on their registered dates" if due else "", auto=False))
    except Exception as e:
        out.append(_r("research_reviews_due", None, f"couldn't read candidates: {e}", auto=False))
    return out


# ---------------------------------------------------------------- monthly
def monthly(conn, t: datetime) -> list[dict]:
    from src.store.db import kv_get, kv_set
    out = []
    try:
        from src.ops import backup
        d = backup.last_drill()
        age = _age_h((d or {}).get("at"), t)
        out.append(_r("restore_drill", bool(d and d.get("ok") and age is not None and age <= 24 * 35),
                      "no restore drill yet" if not d else f"last drill {age / 24:.0f} days ago, {'passed' if d.get('ok') else 'FAILED'}",
                      "run py -3.13 scripts/backup_kora.py --drill on your PC"))
    except Exception as e:
        out.append(_r("restore_drill", None, f"couldn't read the drill record: {e}"))
    sizes = {}
    for name, env, default in (("trades", "KORA_DB_PATH", "data/trades.db"), ("candles", "KORA_CANDLES_DB", "data/candles.db")):
        p = Path(os.environ.get(env) or default)
        try:
            sizes[name] = sum(f.stat().st_size for f in p.parent.glob(p.name + "*")) if p.exists() else None
        except OSError:
            sizes[name] = None
    hist = kv_get(conn, "storage_history", []) or []
    prev = hist[-1] if hist else None
    hist = (hist + [{"at": t.isoformat(), **sizes}])[-24:]
    kv_set(conn, "storage_history", hist)
    growth = []
    for k, v in sizes.items():
        if v is not None and prev and prev.get(k):
            growth.append(f"{k} {v / 1e6:.1f} MB ({(v - prev[k]) / 1e6:+.1f} MB since last month)")
        elif v is not None:
            growth.append(f"{k} {v / 1e6:.1f} MB (first measurement)")
    out.append(_r("storage_growth", True, "; ".join(growth) or "database files not found here", ""))
    try:
        from src.agents import evaluation as EV
        m = EV.metrics(conn)
        c = m["cost_usd"]
        out.append(_r("cost_per_useful_review", None if c["per_material_catch"] is None else True,
                      f"Atlas ${c['total']:.3f} total; per real catch "
                      + (f"${c['per_material_catch']:.3f}" if c["per_material_catch"] is not None else "not measurable yet"), auto=False))
    except Exception as e:
        out.append(_r("cost_per_useful_review", None, str(e), auto=False))
    from src.analyst.config import get_settings
    s = get_settings(conn)
    idle = []
    if (s.get("atlas") or {}).get("enabled") and not os.environ.get("OPENAI_API_KEY"):
        idle.append("Atlas is on but has no key (it makes no calls and costs nothing)")
    if (s.get("feedback_sync") or {}).get("enabled") and not (s.get("feedback_sync") or {}).get("destinations"):
        idle.append("feedback sync is on with no destination")
    out.append(_r("unnecessary_services", not idle, "; ".join(idle) or "nothing switched on without a use", "", auto=False))
    return out


# ---------------------------------------------------------------- quarterly
def quarterly(conn, t: datetime) -> list[dict]:
    out = []
    try:
        from src.analyst import context_model as CM
        m = CM.load(conn) or {}
        g = m.get("global") or m
        enabled = bool(g.get("enabled"))
        out.append(_r("models_vs_baselines", None, ("context filter ON: check its lift still beats no filter" if enabled else
                      "context filter in shadow: it hasn't beaten the no-filter baseline"), "compare on the Research page", auto=False))
    except Exception:
        out.append(_r("models_vs_baselines", None, "no context model trained yet", auto=False))
    pw = bool(os.environ.get("DASHBOARD_PASSWORD"))
    out.append(_r("permissions", None if pw else False, "dashboard password is set" if pw else "no dashboard password",
                  "review Tailscale devices; set DASHBOARD_PASSWORD if anyone else can reach the PC", auto=False))
    try:
        from src.ops import backup
        d = backup.last_drill()
        out.append(_r("recovery_procedure", bool(d and d.get("ok")), "restore drill " + ("passed" if d and d.get("ok") else "missing or failed"),
                      "re-read docs/governance/runbook_backup_restore.md and run the drill", auto=False))
    except Exception:
        out.append(_r("recovery_procedure", None, "couldn't read the drill record", auto=False))
    low = []
    try:
        from src.agents import evaluation as EV
        m = EV.metrics(conn)
        if m["weighted"]["n"] >= EV.MIN_ADJUDICATED and (m["weighted"]["net_ci95"][1] or 0) <= 0:
            low.append("Atlas reviews show no net value: consider narrowing or switching them off")
    except Exception:
        pass
    out.append(_r("retire_low_value", not low, "; ".join(low) or "no measured low-value component", "", auto=False))
    return out


RUNNERS = {"daily": daily, "weekly": weekly, "monthly": monthly, "quarterly": quarterly}


def state(conn) -> dict:
    from src.store.db import kv_get
    return kv_get(conn, KEY, {}) or {}


def run(conn, cadence: str, now=None) -> dict:
    """Run one cadence now. Failing automatic checks open a 'review' incident; passing ones resolve it."""
    from src.store.db import kv_set
    t = _now(now)
    res = RUNNERS[cadence](conn, t)
    try:
        from src.governance import registry as RG
        for r in res:
            if not r["auto"]:
                continue
            if r["ok"] is False:
                RG.open_incident(conn, "review", f"{cadence}:{r['check']}", f"{r['detail']}. {r['action']}".strip(), now=t)
            elif r["ok"] is True:
                RG.resolve_incident(conn, "review", f"{cadence}:{r['check']}", "check passed", now=t)
    except Exception:
        pass
    st = state(conn)
    ok = all(r["ok"] is not False for r in res)
    prev = st.get(cadence) or {}
    st[cadence] = {"last_run": t.isoformat(), "last_ok": t.isoformat() if ok else prev.get("last_ok"),
                   "next_due": (t + CADENCES[cadence]["every"]).isoformat(), "owner": CADENCES[cadence]["owner"],
                   "on_failure": CADENCES[cadence]["on_failure"], "ok": ok, "results": res}
    kv_set(conn, KEY, st)
    return st[cadence]


def run_due(conn, now=None) -> list[str]:
    """Called from the service loop. Runs every cadence whose next due time has passed."""
    t = _now(now)
    st, ran = state(conn), []
    for c in CADENCES:
        nxt = (st.get(c) or {}).get("next_due")
        if not nxt or datetime.fromisoformat(nxt) <= t:
            run(conn, c, t)
            ran.append(c)
    return ran


def summary(conn, now=None) -> list[dict]:
    t = _now(now)
    st = state(conn)
    out = []
    for c, spec in CADENCES.items():
        s = st.get(c) or {}
        out.append({"cadence": c, "owner": spec["owner"], "on_failure": spec["on_failure"], "last_run": s.get("last_run"),
                    "last_ok": s.get("last_ok"), "next_due": s.get("next_due"), "ok": s.get("ok"),
                    "overdue": bool(s.get("next_due") and datetime.fromisoformat(s["next_due"]) <= t),
                    "results": s.get("results") or []})
    return out
