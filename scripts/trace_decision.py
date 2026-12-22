"""Trace one decision end to end on a SANITIZED fixture (brief S0/S8), in a throwaway database.

    python scripts/trace_decision.py                 # prints the traces and writes docs/implementation/traces/*.json

Path traced: finished market bars -> features/analysis -> candidate -> fail-closed decision -> signal + decision ledger ->
Atlas review (fake provider: no network, no key) -> alert delivery check -> paper outcome on sim-1.0 -> feedback ->
backup snapshot + verify. Three cases: one eligible for your review, one blocked (not approved), and one adverse
(eligible, you take it late at a worse price, it stops out): execution leg, cause and linked feedback with a correction.
Each trace carries a fingerprint of everything except random ids, so a re-run proves it is reproducible.

Nothing here is live verification: every input is synthetic and labelled so in the output.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _strip(d: dict, keep=("status", "label", "blockers", "signal_id", "decision_id", "policy_version", "engine_version",
                          "evaluated_at", "expires_at", "actionable", "dimensions")) -> dict:
    return {k: d.get(k) for k in keep if k in d}


def run_case(work: Path, approved: bool, now=None, adverse: bool = False) -> dict:
    from src.agents import ledger as AL
    from src.agents import orchestrator as OR
    from src.agents.providers import FakeProvider
    from src.analyst.engine import analyse_instrument
    from src.feedback import store as FB
    from src.governance import forward as FW
    from src.governance import gate as G
    from src.ops import backup as BK
    from src.ops import sandbox as SB

    now = now or SB.NOW
    steps: list[dict] = []
    conn = SB.env_db(work / "trades.db", now, approve=approved)
    steps.append({"step": "fixture", "note": "synthetic DB: fake live account, synthetic forward record, quote 20 s old",
                  "approved_scope": approved})

    # 1) finished bars -> analysis (the real engine), on synthetic trending candles
    bars = {"H4": SB.trend_bars(220, 240, now), "H1": SB.trend_bars(400, 60, now, step=0.15),
            "M15": SB.trend_bars(300, 15, now, step=0.04)}
    rep = analyse_instrument(SB.META, bars, "H1", {}, {}, live_price=2650.2, now=now)
    found = len(rep.get("candidates") or [])
    steps.append({"step": "analysis", "engine_candidates": found, "bias": rep.get("bias"),
                  "forming_excluded": rep.get("forming_excluded"), "bar_closed": rep.get("bar_closed")})

    # 2) the candidate whose decision is traced: a fixed, documented fixture plan in the engine's own format
    #    (synthetic candles rarely line up with an approved scope, so the trace states which it used)
    cand = SB.candidate()
    rep2 = SB.report(cand)
    steps.append({"step": "candidate", "source": "fixture plan (engine format)", "entry": cand["entry"], "stop": cand["stop"],
                  "tp1": cand["tp1"], "direction": cand["direction"]})

    # 3) decision + ledger
    env = G.Env.load(conn, source="mt5", now=now)
    head = G.evaluate_report(env, rep2, SB.META, SB.last_bar(now))
    d = cand["decision"]
    steps.append({"step": "decision", **_strip(d), "reasons": [r["code"] for r in d["reasons"]]})

    # 4) Atlas review in shadow (fake provider: deterministic, no network)
    reply = {"direction": "bullish", "entry_readiness": "ready", "evidence": "limited", "execution": "feasible",
             "verdict": "caution", "key_points": ["higher lows"], "objections": ["single-timeframe evidence"],
             "missing_evidence": ["forward record on sim-1.0 for this exact version"], "summary": "Plausible, thin evidence.",
             "changes": []}
    settings = {"atlas": {**OR.DEFAULTS}, "watchlist": ["XAUUSD"]}
    try:
        rv = OR.review_candidate(conn, settings, env, rep2, SB.META, cand, bars, provider=FakeProvider(reply), now=now)
        full = AL.review_for(conn, d.get("signal_id")) or {}
        steps.append({"step": "atlas_review", "mode": full.get("mode"), "atlas_available": bool(full.get("atlas_available")),
                      "would_veto": bool(full.get("would_veto")), "status_after": cand["decision"]["status"],
                      "result": (rv or {}).get("status") if isinstance(rv, dict) else str(rv)[:60]})
    except Exception as e:                    # an unavailable reviewer never changes the decision
        steps.append({"step": "atlas_review", "error": str(e)[:200], "status_after": cand["decision"]["status"]})

    # 5) delivery check (no channel configured in the sandbox: nothing is sent)
    from src.analyst import notify
    steps.append({"step": "delivery", "channels": notify.channels(), "would_alert": bool(d.get("actionable")),
                  "sent": False, "note": "sandbox has no channels configured"})

    # 6) paper outcome on the shared simulator: later synthetic bars hit TP1
    t0 = now.replace(minute=0, second=0, microsecond=0)
    drift = -4 if adverse else 4          # adverse case: price falls through the stop
    later = [{"time": (t0 + timedelta(hours=i)).isoformat(), "open": 2650.3 + i * drift, "high": 2652 + i * drift,
              "low": 2648.5 + i * drift, "close": 2651 + i * drift} for i in range(10)]
    plan = {"direction": "long", "entry_type": "market", "entry": 2650.2, "stop": 2640.0, "tp1": 2670.0,
            "known_at": now.isoformat(), "created_at": now.isoformat(), "spread_at_signal": 0.4, "atr_at_signal": 8.0}
    o = FW.resolve(later, plan) or {"status": "pending"}
    steps.append({"step": "paper_outcome", "engine": "sim-1.0", "status": o.get("status"), "net_r": o.get("net_r"),
                  "gross_r": o.get("gross_r"), "cost_r": o.get("cost_r")})

    # 6b) adverse case only: you took it 25 minutes late and filled worse than the plan (S3 execution leg, read-only)
    from src.agents import evaluation as EV
    from src.governance import execution as EX
    leg = None
    if adverse:
        leg = {"side": "buy", "leg_kind": "entry", "volume": 0.01, "expected_price": plan["entry"], "actual_price": 2651.4,
               "tick_size": 0.01, "tick_value": 1.0, "planned_risk_cash": 10.2, "planned_risk_price": plan["entry"] - plan["stop"],
               "benchmark_ask": 2650.4, "decision_at": now.isoformat(), "deal_time": (now + timedelta(minutes=25)).isoformat()}
        m = EX.measure(leg)
        steps.append({"step": "execution_leg", "source": "synthetic deal (read-only ledger; Kora never places it)",
                      "adverse_price": round(m["adverse_price"], 4), "adverse_cash": round(m["adverse_cash"], 4),
                      "adverse_r": round(m["adverse_r"], 4), "delay_basis": m.get("delay_basis"),
                      "decision_to_fill_s": m.get("decision_to_fill_s"),
                      "implementation_shortfall": round(m.get("implementation_shortfall") or 0, 4)})
    # 6c) why did it turn out this way? evidence first; 'unresolved' rather than a guess
    ctx = {"outcome_r": o.get("net_r"), "data_incidents": 0, "quality_ok": True, "setup_n": 3}
    if leg:
        ctx.update({"entry_diff_r": round(EX.adverse("buy", leg["actual_price"], plan["entry"]) / (plan["entry"] - plan["stop"]), 4),
                    "cost_actual_r": o.get("cost_r"), "cost_assumed_r": o.get("cost_r")})
    cause = EV.classify_cause(ctx)
    steps.append({"step": "cause", "inputs": ctx, "cause": cause.get("cause"), "supported": cause.get("supported"),
                  "evidence": cause.get("evidence")})

    # 7) feedback linked to the decision, the reviewer and (adverse) a versioned correction
    links = {"decision_id": d.get("decision_id"), "reviewer": "atlas (shadow)"}
    fb = FB.capture(conn, "disagree" if (adverse or not approved) else "helpful",
                    "stopped out; I entered late" if adverse else "trace fixture note", origin="hub", target_kind="decision",
                    target_id=d.get("decision_id"), code="XAUUSD", signal_id=d.get("signal_id"), now=now, links=links)
    st = {"step": "feedback", "capture_id": fb["capture_id"], "linked_signal": fb.get("signal_id"),
          "links": sorted(k for k, v in links.items() if v)}
    if adverse:
        FB.correct(conn, fb["capture_id"], "stopped out; I entered 25 min late at a worse price", why="added the timing",
                   now=now + timedelta(hours=3))
        item = conn.execute("SELECT * FROM fb_items WHERE capture_id=?", (fb["capture_id"],)).fetchone()
        item = dict(zip([c[0] for c in conn.execute("SELECT * FROM fb_items LIMIT 0").description], item))
        st.update({"raw_note_unchanged": item["note"] == "stopped out; I entered late", "current_note": FB.current_note(conn, item),
                   "note_version": item.get("note_version")})
    steps.append(st)

    # 8) backup snapshot + verify (isolated folder)
    conn.close()
    try:
        snap = BK.snapshot({"trades": work / "trades.db"}, out_root=work / "backups", label="trace")
        ver = BK.verify(snap)
        steps.append({"step": "backup", "verified": bool(ver.get("ok")),
                      "checks": {k: {c: v for c, v in f.items() if c != "error"} for k, f in (ver.get("files") or {}).items()}})
    except Exception as e:
        steps.append({"step": "backup", "error": str(e)[:200]})
    case = "adverse" if adverse else ("eligible" if approved else "blocked")
    return {"case": case, "synthetic": True, "head_status": head["status"], "final_status": d["status"],
            "fingerprint": fingerprint(steps), "steps": steps}


RANDOM_KEYS = {"decision_id", "capture_id", "checks", "result"}


def fingerprint(steps: list[dict]) -> str:
    """Hash of every step except random ids and file timings: equal across re-runs of the same fixture."""
    import hashlib

    def clean(x):
        if isinstance(x, dict):
            return {k: clean(v) for k, v in sorted(x.items()) if k not in RANDOM_KEYS}
        if isinstance(x, list):
            return [clean(v) for v in x]
        return x
    return hashlib.sha256(json.dumps(clean(steps), sort_keys=True, default=str).encode()).hexdigest()[:16]


def main() -> int:
    out_dir = Path(ROOT) / "docs" / "implementation" / "traces"
    out_dir.mkdir(parents=True, exist_ok=True)
    res = {}
    for approved, adverse in ((True, False), (False, False), (True, True)):
        with tempfile.TemporaryDirectory() as td:
            r = run_case(Path(td), approved, adverse=adverse)
        res[r["case"]] = r
        (out_dir / f"trace_{r['case']}.json").write_text(json.dumps(r, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({k: [s["step"] + ":" + str(s.get("status") or s.get("final_status") or "") for s in v["steps"]]
                      for k, v in res.items()}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
