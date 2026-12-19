"""When Atlas works, and on what. Cheap by design: indicators, scanning and stats stay in deterministic Python.

- Setup reviews: every setup that is ELIGIBLE FOR REVIEW, plus a small daily sample of the best non-eligible A/B
  plans on your watchlist (default 6 a day). The sample is what builds Atlas's track record while nothing is approved
  yet: those plans are resolved on real candles, so Atlas's verdicts can be scored. One review per signal, ever.
- Daily review: once a day after the night brief (default 21:30 your time).
- Weekly council: Saturday before the weekly recap (default 19:30), feeding the recap.
- Research critique: when the lab births a strategy, and on demand from the Agents page.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from src.agents import atlas as A
from src.agents import context as CX
from src.agents import ledger as AL
from src.agents import review as RV
from src.agents import schema as S
from src.governance import policy as P

DEFAULTS = {"enabled": True, "mode": "shadow", "required": False, "model": None, "monthly_usd": 1.0, "daily_usd": 0.10,
            "review_setups": True, "sample_per_day": 6, "daily_review": True, "daily_time": "21:30",
            "weekly_council": True, "weekly_time": "19:30", "research_critique": True,
            # S6.02: a preselected random share of the setups Kora turned down is reviewed too (capped per day)
            "reject_sample_rate": 0.10, "reject_max_day": 4}
SKIP_STATUSES = {P.DATA_UNAVAILABLE, P.EXPIRED, P.INVALIDATED}
SKIP_REASONS = {"MARKET_CLOSED", "KILL_SWITCH", "DATA_SIMULATED"}


def cfg(settings: dict) -> dict:
    return {**DEFAULTS, **((settings or {}).get("atlas") or {})}


def ready(settings: dict, provider=None) -> bool:
    from src.agents.providers import key_present
    c = cfg(settings)
    return bool(c["enabled"]) and (provider is not None or key_present())


# ---------------------------------------------------------------- setup reviews
def _reviews_today(conn, now: datetime, sample_only: bool) -> int:
    AL.ensure(conn)
    day0 = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    q = "SELECT COUNT(*) FROM agent_reviews WHERE at >= ?" + \
        (" AND decision_status != ? AND COALESCE(selection, '') != 'random_reject'" if sample_only else "")
    return conn.execute(q, (day0, P.ELIGIBLE_FOR_REVIEW) if sample_only else (day0,)).fetchone()[0]


def _random_rejects_today(conn, now: datetime) -> int:
    AL.ensure(conn)
    day0 = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    return conn.execute("SELECT COUNT(*) FROM agent_reviews WHERE at >= ? AND selection = 'random_reject'", (day0,)).fetchone()[0]


def pick(conn, settings: dict, rep: dict, watchlist: list[str], now: datetime) -> list[dict]:
    """Which of this market's candidates Atlas should review now (most markets: none)."""
    c = cfg(settings)
    if not c["review_setups"]:
        return []
    out = []
    for cand in (rep.get("candidates") or [])[:1]:
        d = cand.get("decision") or {}
        sid = d.get("signal_id")
        if not sid or d.get("status") in SKIP_STATUSES or {r["code"] for r in d.get("reasons") or []} & SKIP_REASONS:
            continue
        if AL.review_for(conn, sid):
            # already reviewed (maybe while it was Watch): in veto mode an objection still applies once it turns eligible
            if c["mode"] == "veto" and d.get("status") == P.ELIGIBLE_FOR_REVIEW:
                out.append(cand)
            continue
        from src.agents import evaluation as EV
        sel = EV.preselect(conn, rep["code"], d, float(c.get("reject_sample_rate") or 0), now)   # decided before any review
        if d.get("status") == P.ELIGIBLE_FOR_REVIEW:
            cand["_selection"], cand["_selection_p"] = "eligible", 1.0
            out.append(cand)
        elif sel and sel["stratum"] == "reject" and sel["selected"]:
            if _random_rejects_today(conn, now) < int(c.get("reject_max_day") or 0):
                cand["_selection"], cand["_selection_p"] = "random_reject", sel["p"]
                out.append(cand)
            else:
                EV.mark_skipped(conn, sid, "daily cap for random rejects reached")
        elif (rep["code"] in watchlist and (cand.get("score") or cand.get("confidence") or 0) >= 55
              and _reviews_today(conn, now, sample_only=True) < int(c["sample_per_day"])):
            out.append(cand)
    return out


def review_candidate(conn, settings: dict, env, rep: dict, meta: dict, cand: dict, bars_by_tf: dict, *, provider=None,
                     now: datetime | None = None) -> dict | None:
    """Kora's engine view (free) + Atlas blind read + Atlas review of the plan; recorded; veto applied only in veto mode."""
    from src.governance import evidence as EV
    from src.governance import gate as GATE
    from src.governance import lifecycle as LC
    from src.ingest import sessions as SS
    from src.store.db import kv_get
    now = now or datetime.now(timezone.utc)
    c = cfg(settings)
    d = cand.get("decision") or {}
    sid = d.get("signal_id")
    existing = AL.review_for(conn, sid)
    if existing:
        if c["mode"] == "veto" and existing.get("would_veto") and d.get("status") == P.ELIGIBLE_FOR_REVIEW and existing.get("atlas"):
            RV.apply_veto(conn, cand, existing["atlas"])
        return existing
    import time
    from src.governance import authorship as AU
    from src.governance.ledger import stable_hash
    scope = LC.scope_of(GATE.setup_key(cand), rep["code"])
    ev = EV.report(conn, scope)
    # S1.03: one immutable, redacted market snapshot, the same for both agents
    hours = kv_get(conn, SS.KEY, {}) or {}
    q = (getattr(env, "quotes", None) or {}).get(rep["code"]) or {}
    spread = {"now": round(q["ask"] - q["bid"], 6)} if q.get("ask") and q.get("bid") else None
    news = CX.news_for(getattr(env, "calendar", None) or [], (meta or {}).get("currencies") or [], now)
    hsum = SS.summary(hours.get(rep["code"]))
    mkt = CX.market(rep, bars_by_tf, now, hsum, spread, news)
    snap = AL.record_snapshot(conn, mkt, code=rep["code"], signal_id=sid, redaction_version=CX.REDACTION_VERSION, now=now)
    missing = CX.missing_inputs(rep, bars_by_tf, spread, hsum)
    expires = min(x for x in (d.get("expires_at"), (now + timedelta(hours=24)).isoformat()) if x)
    evidence_ids = [x for x in (sid, d.get("decision_id"), "evidence:" + stable_hash(ev.get("label") or ev)) if x]
    try:
        from src.analyst import autopilot as AP
        kora_made = {s["id"] for s in AP.strategies(conn)}
    except Exception:
        kora_made = set()
    plan_rv = AU.reviewer_plan(AU.get(conn, scope, kora_made))
    # S6.01: Kora's view is logged BEFORE Atlas is asked anything
    kora = S.kora_view(rep, cand, d, ev)
    kid = AL.record_assessment(conn, "setup_review", "kora", "engine", kora, code=rep["code"], signal_id=sid,
                               decision_id=d.get("decision_id"), now=now, snapshot_id=snap, prompt_version="engine-deterministic",
                               model="kora-engine", evidence=evidence_ids, missing=missing, expires_at=expires)
    kora_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    leaks = CX.redaction_problems(mkt)
    t0 = time.monotonic()
    if leaks:                       # never send a packet that fails the redaction check: the review is unavailable
        blind_v, bid, err1 = None, None, "redaction check failed: packet not sent"
    else:
        blind_v, bid, err1 = A.blind(conn, settings, mkt, provider=provider, now=now)
    t1 = time.monotonic()
    model = getattr(provider, "model", None) or A.atlas_model(settings)
    bid_a = AL.record_assessment(conn, "setup_review", "atlas", "blind", blind_v, run_id=bid, code=rep["code"], signal_id=sid,
                                 decision_id=d.get("decision_id"), now=now, snapshot_id=snap,
                                 prompt_version=A.prompt_version("blind"), model=model, evidence=[], missing=missing,
                                 expires_at=expires, latency_ms=int((t1 - t0) * 1000)) if blind_v else None
    atlas_v, rid, err2 = (None, None, err1) if err1 and not blind_v else \
        A.review(conn, settings, mkt, CX.plan(rep, cand, d, ev, kora), blind_v, provider=provider, now=now)
    t2 = time.monotonic()
    aid = AL.record_assessment(conn, "setup_review", "atlas", "review", atlas_v, run_id=rid, code=rep["code"], signal_id=sid,
                               decision_id=d.get("decision_id"), now=now, snapshot_id=snap,
                               prompt_version=A.prompt_version("review"), model=model, evidence=evidence_ids,
                               missing=missing, expires_at=expires, latency_ms=int((t2 - t1) * 1000)) if atlas_v else None
    agree = RV.compare(kora, atlas_v, blind_v)
    cons = RV.consolidate(d, kora, atlas_v, agree)
    cls = RV.classify(d, kora, atlas_v, blind_v, agree)
    kind = None if atlas_v is not None else _err_kind(conn, rid or bid, err2)
    row = {"code": rep["code"], "signal_id": sid, "decision_id": d.get("decision_id"), "decision_status": d.get("status"),
           "setup": cand.get("setup_name") or cand.get("setup"), "direction": cand.get("direction"), "mode": c["mode"],
           "atlas_available": atlas_v is not None, "kora_id": kid, "atlas_blind_id": bid_a, "atlas_review_id": aid,
           "agreement": agree, "consolidated": {**cons, "error": err2 if atlas_v is None else None, "routing": cls["items"],
                                               "reviewer_plan": plan_rv},
           "would_veto": RV.would_veto(atlas_v), "snapshot_id": snap, "independent": plan_rv["atlas_independent"],
           "conflict": "critical" if cls["critical"] else ("none" if atlas_v else None), "conflict_detail": cls,
           "expires_at": expires, "review_state": "available" if atlas_v is not None else f"unavailable:{kind}",
           "selection": cand.get("_selection") or ("eligible" if d.get("status") == P.ELIGIBLE_FOR_REVIEW else "sample"),
           "selection_p": cand.get("_selection_p"), "kora_logged_at": kora_at,
           "atlas_done_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
           "latency_ms": int((t2 - t0) * 1000)}
    AL.record_review(conn, row, now=now)
    try:
        from src.agents import evaluation as EV
        if atlas_v is not None:
            EV.mark_reviewed(conn, sid)
        else:
            EV.mark_skipped(conn, sid, f"Atlas unavailable: {kind}")
    except Exception:
        pass
    if c["mode"] == "veto" and atlas_v and RV.would_veto(atlas_v) and d.get("status") == P.ELIGIBLE_FOR_REVIEW:
        RV.apply_veto(conn, cand, atlas_v)
    return AL.review_for(conn, sid)


def _err_kind(conn, run_id: str | None, err: str | None) -> str:
    """Why Atlas was unavailable: timeout, network, budget, auth, paused, redaction, ... (never 'agreed')."""
    if err and err.startswith("redaction"):
        return "redaction"
    if run_id:
        r = conn.execute("SELECT error_kind FROM agent_runs WHERE run_id = ?", (run_id,)).fetchone()
        if r and r[0]:
            return r[0]
    return "error"


# ---------------------------------------------------------------- daily review, weekly council
def _local(now: datetime) -> datetime:
    return now.astimezone()


def _due(conn, job: str, at_hm: str, period: str, now: datetime, weekday: int | None = None) -> bool:
    loc = _local(now)
    if weekday is not None and loc.weekday() != weekday:
        return False
    try:
        hh, mm = (int(x) for x in at_hm.split(":"))
    except ValueError:
        return False
    start = loc.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return start <= loc <= start + timedelta(hours=3) and not AL.last_note(conn, job, period)


def daily_facts(conn, now: datetime) -> str:
    day0 = _local(now).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
    lines = [f"DAILY FACTS for {_local(now).date().isoformat()} (your local day), computed by Kora's database."]
    counts = conn.execute("SELECT status, COUNT(*) n FROM gov_decisions WHERE evaluated_at >= ? GROUP BY status", (day0,)).fetchall()
    lines.append("Decisions recorded today by status: " + (", ".join(f"{r['status']} {r['n']}" for r in counts) or "none") + ".")
    reasons: dict = {}
    for (rj,) in conn.execute("SELECT reasons_json FROM gov_decisions WHERE evaluated_at >= ?", (day0,)).fetchall():
        for r in json.loads(rj or "[]"):
            reasons[r["code"]] = reasons.get(r["code"], 0) + 1
    if reasons:
        lines.append("Most common blocking reasons: " + ", ".join(f"{k} {v}" for k, v in sorted(reasons.items(), key=lambda x: -x[1])[:6]) + ".")
    made = conn.execute("SELECT code, setup, direction, grade FROM kora_plans WHERE created_at >= ?", (day0,)).fetchall()
    lines.append(f"Plans Kora recorded today: {len(made)}" + (": " + "; ".join(f"{r['code']} {r['setup']} {r['direction']} {r['grade']}" for r in made[:10]) if made else "") + ".")
    res = conn.execute("SELECT code, setup, direction, status, net_r FROM kora_plans WHERE resolved_at >= ? AND net_r IS NOT NULL", (day0,)).fetchall()
    if res:
        lines.append("Plans resolved today (net R after costs): " + "; ".join(f"{r['code']} {r['setup']} {r['direction']} {r['status']} {r['net_r']:+.2f}R" for r in res[:12]) + ".")
        won = [r for r in res if (r["net_r"] or 0) > 0]
        lines.append(f"{len(won)} of {len(res)} resolved plans made money; none were live-eligible unless approved.")
    else:
        lines.append("No plans resolved today.")
    rv = AL.reviews(conn, 30, since=day0)
    if rv:
        dis = [r for r in rv if (r.get("agreement") or {}).get("blind_agrees") is False]
        lines.append(f"Atlas reviewed {len(rv)} setups today; disagreed with Kora on direction {len(dis)} times; "
                     f"would have vetoed {sum(1 for r in rv if r['would_veto'])}.")
    inc = conn.execute("SELECT kind, detail FROM gov_incidents WHERE started_at >= ?", (day0,)).fetchall()
    if inc:
        lines.append("Data incidents today: " + "; ".join(f"{r['kind']}: {(r['detail'] or '')[:80]}" for r in inc[:4]) + ".")
    return "\n".join(lines)


DAILY_TASK = ("Review today. In findings: what the numbers say about Kora's signals and gates (too strict? too loose? "
              "a market or setup that keeps failing?). In concerns: anything that looks wrong with the data or the process. "
              "In experiments: at most 2 tests worth running, each with a testable hypothesis. Don't repeat the numbers back; "
              "interpret them. If there's too little to say, say so in the headline and keep lists short.")


def weekly_facts(conn, now: datetime) -> str:
    since = (now - timedelta(days=7)).isoformat()
    lines = [f"WEEKLY FACTS for the 7 days to {_local(now).date().isoformat()}."]
    rows = conn.execute("SELECT code, setup, COUNT(*) n, AVG(net_r) avg_r, SUM(CASE WHEN net_r > 0 THEN 1 ELSE 0 END) won "
                        "FROM kora_plans WHERE resolved_at >= ? AND net_r IS NOT NULL GROUP BY code, setup ORDER BY n DESC", (since,)).fetchall()
    if rows:
        lines.append("Resolved plans by market and setup (net R after costs): " + "; ".join(
            f"{r['code']} {r['setup']}: {r['n']} plans, {r['won']} won, avg {r['avg_r']:+.2f}R" for r in rows[:14]) + ".")
    else:
        lines.append("No plans resolved this week.")
    ev = conn.execute("SELECT scope, from_state, to_state, actor FROM gov_lifecycle_events WHERE created_at >= ?", (since,)).fetchall()
    if ev:
        lines.append("Strategy lifecycle changes: " + "; ".join(f"{r['scope']} {r['from_state']}->{r['to_state']} ({r['actor']})" for r in ev[:10]) + ".")
    try:
        from src.analyst import coach
        from src.store.db import get_trades
        ad = coach.weekly_adherence(conn, get_trades(conn), since)
        if ad:
            lines.append("JoWayne's process this week (from his journal, counts only): " + " ".join(ad) + ".")
    except Exception:
        pass
    from src.agents import scorecard as SC
    sc = SC.scorecard(conn)
    lines.append("Atlas's own track record: " + sc["verdict"])
    return "\n".join(lines)


WEEKLY_TASK = ("Weekly council for JoWayne's Sunday planning. findings: the 3 most useful things about strategy performance "
               "and his process this week. concerns: what could be hurting him (be direct, no shame, no push to win it back). "
               "experiments: at most 2. questions_for_jowayne: at most 2 questions that would change what Kora does.")


def run_scheduled(conn, settings: dict, now: datetime | None = None, provider=None) -> list[str]:
    """Called every minute by the service. Returns the jobs it ran."""
    now = now or datetime.now(timezone.utc)
    c, ran = cfg(settings), []
    try:                                  # S6.09: free, so it runs whether or not Atlas has a key
        from src.agents import evaluation as EV
        if EV.classify_resolved(conn, now=now):
            ran.append("causes")
    except Exception:
        pass
    if not ready(settings, provider):
        return ran
    day = _local(now).date().isoformat()
    if c["daily_review"] and _due(conn, "daily", c["daily_time"], day, now):
        n, rid, err = A.note(conn, settings, "daily", daily_facts(conn, now), DAILY_TASK, provider=provider, now=now)
        AL.record_note(conn, "daily", n or {"headline": f"Atlas couldn't run the daily review: {err}"}, period=day, run_id=rid, now=now)
        ran.append("daily")
    wk = f"{_local(now).isocalendar()[0]}-W{_local(now).isocalendar()[1]:02d}"
    if c["weekly_council"] and _due(conn, "weekly", c["weekly_time"], wk, now, weekday=5):
        n, rid, err = A.note(conn, settings, "weekly", weekly_facts(conn, now), WEEKLY_TASK, provider=provider, now=now)
        AL.record_note(conn, "weekly", n or {"headline": f"Atlas couldn't run the weekly council: {err}"}, period=wk, run_id=rid, now=now)
        ran.append("weekly")
    return ran


# ---------------------------------------------------------------- research critique
CRITIQUE_TASK = ("Critique this research result as a sceptical quant. findings: what the evidence does and doesn't show. "
                 "concerns: overfitting, multiple testing, small or clustered samples, regime dependence, costs, holdout reuse. "
                 "experiments: at most 2 tests that would most quickly show whether the edge is real. Never call it proven.")


def lab_facts(s: dict) -> str:
    e = s.get("evidence") or {}
    f = s.get("forward") or {}
    return (f"LAB STRATEGY {s.get('label') or s.get('id')} on {s.get('code')} {s.get('tf')} (born {str(s.get('born'))[:10]}, "
            f"simulator {s.get('engine_version')}).\nRule parameters: {json.dumps(s.get('params'), default=str)[:900]}\n"
            f"Discovery {e.get('discovery')}; validation {e.get('validation')}; holdout {e.get('holdout')}.\n"
            f"Holdout effective n {e.get('holdout_n_eff')} over {e.get('holdout_days')} days; holdout seen before by this family "
            f"{e.get('holdout_prior_looks')} times; {e.get('holdout_tests')} holdout tests in the run; {e.get('tested_ideas')} ideas tried; "
            f"p-value {e.get('p_value')}; confidence after the haircut {e.get('confidence')}% (computed by the lab, not by you).\n"
            f"Forward test so far: {f.get('n', 0)} trades, {f.get('won', 0)} won, avg {f.get('avg_r', 0):+.2f}R, loss streak {f.get('loss_streak', 0)}.")


def critique(conn, settings: dict, subject: str, facts: str, provider=None, now: datetime | None = None) -> dict:
    n, rid, err = A.note(conn, settings, "research", facts, CRITIQUE_TASK, provider=provider, now=now)
    payload = n or {"headline": f"Atlas couldn't critique this: {err}", "findings": [], "concerns": [], "experiments": [],
                    "questions_for_jowayne": []}
    nid = AL.record_note(conn, "research", payload, subject=subject, run_id=rid, now=now)
    return {"note_id": nid, "ok": n is not None, "error": err, **payload}


def critique_new_births(conn, settings: dict, provider=None, now: datetime | None = None) -> int:
    """Each lab-born strategy gets one critique, the first time Atlas sees it."""
    if not cfg(settings)["research_critique"] or not ready(settings, provider):
        return 0
    from src.analyst import autopilot as AP
    done = {n.get("subject") for n in AL.notes(conn, "research", 500)}
    k = 0
    for s in AP.active(conn):
        subj = f"lab:{s.get('id')}"
        if subj in done:
            continue
        critique(conn, settings, subj, lab_facts(s), provider=provider, now=now)
        k += 1
        if k >= 2:      # at most two a day
            break
    return k
