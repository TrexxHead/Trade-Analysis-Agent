"""Glue between Kora's analysis and the decision policy.

Env.load() gathers everything the gates need ONCE per scan (quotes, account identity, positions,
calendar age, playbook switches, settings), point-in-time. evaluate_report() then decides every candidate
of a market report, records each distinct plan in the signal ledger and each status change in the
decision ledger, and attaches the decision to the candidate (cand["decision"]) and the report
(rep["decision"] = the market's headline decision). Telegram, briefs, the hub and the chat all read
these same attached decisions - nobody recomputes their own version.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from src.governance import ledger as L
from src.governance import lifecycle as LC
from src.governance import policy as P
from src.governance.decision import decide

TF_MIN = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440}
LIMIT_FILL_BARS = 6


class Env:
    def __init__(self, **kw):
        self.__dict__.update(kw)

    @classmethod
    def load(cls, conn, settings: dict | None = None, source: str | None = None, now: datetime | None = None,
             last_cycle_at: str | None = None) -> "Env":
        from src.analyst.config import get_settings
        from src.store import accounts as AC
        from src.store.db import get_quotes, kv_get, kv_get_with_time
        L.ensure(conn)
        s = settings or get_settings(conn)
        t = now or datetime.now(timezone.utc)
        acct = kv_get(conn, "account") or {}
        fr = AC.freshness(conn)
        seen = (kv_get(conn, "account_seen") or {}).get("at")      # age measured at the decision time, not the wall clock
        try:
            fr["age_s"] = (t - datetime.fromisoformat(seen)).total_seconds() if seen else None
        except ValueError:
            fr["age_s"] = None
        mode = ("demo" if AC.is_demo(acct) else "live") if acct else None
        cal, cal_at = kv_get_with_time(conn, "calendar")
        cal_age = None
        if cal_at:
            try:
                cal_age = (t - datetime.fromisoformat(cal_at)).total_seconds() / 3600
            except ValueError:
                cal_age = None
        try:
            positions = AC.all_positions(conn)
        except Exception:
            positions = []
        if source is None:
            from src.live.sources import resolve_source_name
            try:
                source = resolve_source_name()
            except Exception:
                source = None
        svc_age = None
        if last_cycle_at:
            try:
                svc_age = (t - datetime.fromisoformat(last_cycle_at)).total_seconds()
            except ValueError:
                svc_age = None
        gov = dict(s.get("governance") or {})
        nt = s.get("notify") or {}
        gov.setdefault("max_reviews_day", nt.get("max_setups_day", P.DEFAULTS["max_reviews_day"]))
        gov.setdefault("cooldown_h", nt.get("cooldown_hours", P.DEFAULTS["cooldown_h"]))
        # your limits, from the ledger: reviews already sent today (local day) and the last one per market+direction
        day0 = t.astimezone().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
        alerted = [dict(r) for r in conn.execute(
            "SELECT d.code, d.signal_id, s.direction, d.evaluated_at FROM gov_decisions d "
            "LEFT JOIN gov_signals s ON s.signal_id = d.signal_id "
            "WHERE d.alerted = 1 AND d.status = ? AND d.evaluated_at >= ? ORDER BY d.evaluated_at",
            (P.ELIGIBLE_FOR_REVIEW, (t - timedelta(hours=48)).isoformat()))]
        reviews_today = sum(1 for a in alerted if a["evaluated_at"] >= day0)
        last_loss = None
        try:
            reg = AC.registry(conn)
            for r in conn.execute("SELECT account_id, close_time FROM trades WHERE pnl < 0 ORDER BY close_time DESC LIMIT 50"):
                if AC.kind(reg, r["account_id"]) == "live":
                    last_loss = r["close_time"]
                    break
        except Exception:
            last_loss = None
        feed = kv_get(conn, "feed_state") or {}
        hb = kv_get(conn, "heartbeat") or {}
        dd = None
        if mode == "live":
            try:
                from src.governance import drawdown as DD
                dd = DD.current(conn)
            except Exception:
                dd = None
        return cls(conn=conn, settings=s, gov=gov, now=t, source=source, drawdown=dd,
                   hours=kv_get(conn, "trading_hours", {}) or {}, feed_errors=dict(hb.get("errors") or {}),
                   feed_fallback=bool(feed.get("fallback")) and (source or feed.get("source")) == feed.get("source"),
                   alerted=alerted, reviews_today=reviews_today, last_live_loss_at=last_loss, day0=day0,
                   calibrated_at=kv_get(conn, "trained_at"),
                   quotes=get_quotes(conn), account={"mode": mode, "age_s": fr.get("age_s"),
                                                     "reading_demo_only": fr.get("reading_demo_only")},
                   positions=positions, calendar=cal or [], calendar_age_h=cal_age,
                   playbook=(kv_get(conn, "playbook", {}) or {}).get("entries") or {},
                   interval_s=int(s.get("interval_minutes", 15)) * 60, service_age_s=svc_age, scope_cache={})

    # ---- helpers
    def next_news(self, meta: dict) -> tuple[float | None, str | None]:
        ccys = set(meta.get("currencies") or [])
        best = (None, None)
        for e in self.calendar:
            try:
                t = datetime.fromisoformat(e["time"])
            except (KeyError, ValueError, TypeError):
                continue
            if e.get("impact") != "High" or e.get("currency") not in ccys:
                continue
            mins = (t - self.now).total_seconds() / 60
            if -15 <= mins and (best[0] is None or mins < best[0]):
                best = (max(mins, 0.0), f"{e.get('currency')} {e.get('title', '')}".strip())
        return best

    def scope_info(self, setup: str, code: str) -> dict:
        sc = LC.scope_of(setup, code)
        if sc not in self.scope_cache:
            st = LC.state(self.conn, sc, self.now)
            probs = LC.approval_problems(self.conn, sc, st, self.now) if st["state"] == P.APPROVED else []
            exc = st.get("exception")
            pb = self.playbook.get(sc) or {}
            self.scope_cache[sc] = {"scope": sc, "state": st["state"], "problems": probs,
                                    "exception": exc.get("expires_at") if exc else None,
                                    "playbook_off": pb.get("status") == "off"}
        return self.scope_cache[sc]


def review_info(env, signal_id: str | None) -> dict:
    """S1.05: the independent-review state for a signal, from the agent ledger and your Atlas settings. Read-only."""
    try:
        from src.agents import ledger as AL
        from src.agents import orchestrator as OR
        c = OR.cfg(getattr(env, "settings", None) or {})
    except Exception:
        return {"required": False, "mode": "shadow", "present": False}
    info = {"required": bool(c.get("required")), "mode": c.get("mode") or "shadow", "present": False}
    if not signal_id or getattr(env, "conn", None) is None:
        return info
    try:
        rv = AL.review_for(env.conn, signal_id)
    except Exception:
        rv = None
    if not rv:
        return info
    exp = rv.get("expires_at")
    try:
        expired = bool(exp) and datetime.fromisoformat(exp) <= env.now
    except ValueError:
        expired = False
    atlas = rv.get("atlas") or {}
    ind = rv.get("independent")
    return {**info, "present": True, "available": bool(rv.get("atlas_available")), "expired": expired,
            "would_veto": bool(rv.get("would_veto")), "objection": ((atlas.get("objections") or [None])[0] or atlas.get("summary")),
            "conflict": rv.get("conflict"), "conflict_detail": (rv.get("routing") or {}).get("detail"),
            "independent": None if ind is None else bool(ind), "state": rv.get("review_state")}


def setup_key(cand: dict) -> str:
    from src.analyst import playbook as PB
    return PB.setup_key(cand)


def validity_s(cand: dict, tf: str, interval_s: int) -> float:
    m = TF_MIN.get(tf, 60) * 60
    if cand.get("entry_type") == "limit":
        return m * LIMIT_FILL_BARS
    return max(m, interval_s)


def signal_key(code: str, setup: str, cand: dict, tf: str, atr: float | None) -> str:
    unit = (atr or abs(cand["entry"] - cand["stop"]) or 1.0) * 0.25
    return "|".join([setup, code, tf, cand["direction"], cand.get("entry_type", "market"),
                     str(round(cand["entry"] / unit)), str(round(cand["stop"] / unit))])


def build_input(env: Env, rep: dict, meta: dict, cand: dict | None, tf: str, bar_time: str | None,
                signal: dict | None = None) -> dict:
    from src.ingest import sessions as SS
    code = rep["code"]
    hours = getattr(env, "hours", None) or {}
    kind = meta.get("kind") or rep.get("kind") or ""
    is_open = SS.market_open(code, kind, env.now, hours)
    q = env.quotes.get(code)
    mins, title = env.next_news(meta)
    inp = {"now": env.now, "code": code, "kind": meta.get("kind") or rep.get("kind"), "gov": env.gov, "source": env.source,
           "feed_fallback": bool(getattr(env, "feed_fallback", False)),
           "service_age_s": env.service_age_s, "interval_s": env.interval_s, "quote": q, "bar_time": bar_time,
           "tf_minutes": TF_MIN.get(tf, 60), "market_open": is_open,
           "reopens": None if is_open else SS.reopens(code, env.now, hours),
           "feed_error": (getattr(env, "feed_errors", None) or {}).get(code),
           "bar_abnormal": rep.get("bar_check") if (rep.get("bar_check") or {}).get("tf", tf) == tf else None,
           "account": env.account, "positions": env.positions,
           "calendar": {"age_h": env.calendar_age_h, "next_high_min": mins, "next_high_title": title}}
    if cand is not None:
        inp["cand"] = cand
        inp["scope"] = env.scope_info(setup_key(cand), code)
        inp["signal"] = signal or {}
        # a signal never blocks itself: its own earlier review doesn't count toward its cooldown or the daily cap
        sid = (signal or {}).get("signal_id")
        others = [a for a in getattr(env, "alerted", []) if not sid or a.get("signal_id") != sid]
        same = [a["evaluated_at"] for a in others if a["code"] == code and a.get("direction") == cand["direction"]]
        own_today = sum(1 for a in getattr(env, "alerted", []) if sid and a.get("signal_id") == sid
                        and a["evaluated_at"] >= getattr(env, "day0", ""))
        inp["limits"] = {"reviews_today": max(0, getattr(env, "reviews_today", 0) - own_today),
                         "last_review_same_dir_at": same[-1] if same else None,
                         "last_live_loss_at": getattr(env, "last_live_loss_at", None),
                         "drawdown": getattr(env, "drawdown", None)}
        inp["calibrated_at"] = getattr(env, "calibrated_at", None)
        inp["review"] = review_info(env, sid)
    return inp


def _context(rep: dict, cand: dict, env=None) -> dict:
    """Point-in-time context frozen with the signal (only what was known at the time, from finished bars).
    Carries the feature schema version and names every value that was missing, so a later study can tell
    'feature was 0' from 'feature wasn't available'."""
    from src.analyst import context_model as CM
    reg = rep.get("regime") or {}
    h1 = (rep.get("reads") or {}).get(rep.get("exec_tf", "H1")) or {}
    x = cand.get("ctx_x")
    feats = dict(zip(CM.FEATURES, x)) if isinstance(x, (list, tuple)) and len(x) == len(CM.FEATURES) else {}
    ctx = {"feature_schema_version": P.FEATURE_SCHEMA_VERSION, "features": feats,
           "bias": rep.get("bias"), "alignment": rep.get("alignment"), "regime": reg.get("primary"),
           "adx": h1.get("adx"), "volatility": h1.get("volatility"), "atr_pct": h1.get("atr_pct"),
           "rule_score": cand.get("score"), "confidence_score": cand.get("confidence"), "grade": cand.get("grade"),
           "fit": cand.get("fit"), "price": rep.get("price"), "bar_closed": rep.get("bar_closed"),
           "forming_excluded": rep.get("forming_excluded"),
           "feed": {"source": getattr(env, "source", None), "fallback": bool(getattr(env, "feed_fallback", False)),
                    "account_mode": (getattr(env, "account", None) or {}).get("mode")},
           "sizing": {k: (cand.get("sizing") or {}).get(k) for k in ("tradable", "reason", "lots", "risk_usd")}}
    ctx["missing"] = sorted([k for k in CM.FEATURES if k not in feats] +
                            [k for k in ("bias", "regime", "adx", "volatility", "atr_pct", "rule_score", "price") if ctx.get(k) is None])
    return ctx


def evaluate_candidate(env: Env, rep: dict, meta: dict, cand: dict, tf: str, bar_time: str | None,
                       record: bool = True) -> dict:
    code = rep["code"]
    setup = setup_key(cand)
    sig = None
    if record:
        q = env.quotes.get(code) or {}
        key = signal_key(code, setup, cand, tf, rep.get("atr"))
        sig = L.upsert_signal(env.conn, key, {
            "scope": LC.scope_of(setup, code), "version_id": LC.version_of(env.conn, setup, env.settings), "code": code,
            "timeframe": tf, "direction": cand["direction"], "entry_type": cand.get("entry_type", "market"),
            "entry": cand["entry"], "stop": cand["stop"], "tp1": cand["tp1"], "tp2": cand.get("tp2"),
            "planned_r": cand.get("rr1"), "data_asof": bar_time, "quote_asof": q.get("updated_at"), "source": env.source,
            "account_mode": env.account.get("mode"), "context_json": json.dumps(_context(rep, cand, env), default=str)},
            validity_s(cand, tf, env.interval_s), env.now, atr=rep.get("atr"))
        try:   # K03-b: remember the exact rules this version stands for
            from src.governance import registry as RG
            RG.see_version(env.conn, sig.get("version_id"), setup, LC.rules_of(env.conn, setup, env.settings), env.now)
        except Exception:
            pass
    else:
        v = validity_s(cand, tf, env.interval_s)
        sig = {"valid_until": (env.now + timedelta(seconds=v)).isoformat()}
    d = decide(build_input(env, rep, meta, cand, tf, bar_time, sig))
    if record:
        d = L.record_decision(env.conn, d)
    cand["decision"] = d
    try:
        cand["confidence_parts"] = confidence_parts(env, rep, cand, setup)
    except Exception as e:          # a label must never break a decision
        cand["confidence_parts"] = {"error": str(e)}
    return d


def confidence_parts(env: Env, rep: dict, cand: dict, setup: str) -> dict:
    """K10-a: five separate answers instead of one number (see governance/confidence.py)."""
    from src.analyst import context_model as CM
    from src.governance import confidence as CF
    from src.governance import evidence as EV
    cache = env.__dict__.setdefault("_ev_cache", {})
    sc = LC.scope_of(setup, rep["code"])
    if sc not in cache:
        cache[sc] = EV.report(env.conn, sc)
    if "_ctx_store" not in env.__dict__:
        env._ctx_store = CM.load(env.conn)
    return CF.parts(rep, cand, cache[sc], CM.model_for(env._ctx_store, rep["code"]), env)


def evaluate_report(env: Env, rep: dict, meta: dict, candles_by_tf: dict | None = None, record: bool = True) -> dict:
    """Decide every candidate of one market. Returns the market's headline decision."""
    tf = rep.get("exec_tf") or "H1"
    bars = (candles_by_tf or {}).get(tf) or []
    bar_time = bars[-1]["time"] if bars else None
    if bars:                                  # A31: judged on finished bars against the market's own history
        from src.ingest import quality as QL
        ab = QL.abnormal_bar(bars, tf, env.now)
        rep["bar_check"] = dict(ab, tf=tf) if ab else None
    ds = []
    for c in rep.get("candidates") or []:
        try:
            ds.append(evaluate_candidate(env, rep, meta, c, c.get("timeframe") or tf, bar_time, record))
        except Exception as e:        # a broken candidate must never become eligible
            c["decision"] = {"status": P.NOT_ELIGIBLE, "label": P.LABEL[P.NOT_ELIGIBLE], "tone": "r",
                             "summary": f"Not eligible: couldn't evaluate ({e})", "reasons": [], "blockers": ["EVAL_ERROR"],
                             "actionable": False, "code": rep["code"], **P.versions()}
            ds.append(c["decision"])
    if ds:
        head = max(ds, key=lambda d: P.SEVERITY[d["status"]])     # the market's most permissive candidate
    else:
        head = decide(build_input(env, rep, meta, None, tf, bar_time))
        if record:
            head = L.record_decision(env.conn, head)
    rep["decision"] = head
    _rewrite_verdict(rep)
    rep["decisions_count"] = _count(ds) if ds else {head["status"]: 1}
    return head


def refresh_head(rep: dict) -> None:
    """Re-derive the market's headline after a candidate's decision changed (an Atlas veto, in veto mode)."""
    ds = [c["decision"] for c in rep.get("candidates") or [] if c.get("decision")]
    if not ds:
        return
    rep["decision"] = max(ds, key=lambda d: P.SEVERITY[d["status"]])
    _rewrite_verdict(rep)
    rep["decisions_count"] = _count(ds)


def _rewrite_verdict(rep: dict) -> None:
    """Make the market's one-line verdict say what the gates decided, never just what the engine found."""
    cands = [c for c in rep.get("candidates") or [] if c.get("decision")]
    best = max(cands, key=lambda c: c.get("confidence") or 0) if cands else None
    d = (best or {}).get("decision")
    if not best or not d:
        return
    what = f"{best.get('setup_name')} {best.get('direction')} ({best.get('grade')}-grade, score {best.get('confidence')})"
    if d.get("actionable"):
        rep["verdict"] = f"Eligible for your review: {what}, {best.get('rr1')}R to TP1. Your call, not an instruction."
        rep["verdict_tone"] = "g"
        return
    why = next((r["message"] for r in d.get("reasons") or []), None) or d.get("summary") or ""
    rep["verdict"] = f"{d.get('label') or d.get('status')}: {what}. {why}".strip()
    rep["verdict_tone"] = "r" if d.get("tone") == "r" else "a"


def _count(ds: list[dict]) -> dict:
    out: dict = {}
    for d in ds:
        out[d["status"]] = out.get(d["status"], 0) + 1
    return out


def eligible(cand: dict) -> bool:
    return bool((cand.get("decision") or {}).get("actionable"))


def decision_for_candidate(conn, rep: dict, cand: dict, env: Env | None = None) -> dict:
    """The decision attached to a candidate; if a caller has a candidate without one (an old saved
    analysis, a test), compute it read-only - never assume it's eligible."""
    if cand.get("decision"):
        return cand["decision"]
    from src.analyst.config import by_code
    env = env or Env.load(conn)
    meta = by_code().get(rep["code"]) or {"code": rep["code"], "kind": rep.get("kind")}
    return evaluate_candidate(env, rep, meta, cand, cand.get("timeframe") or rep.get("exec_tf") or "H1", None, record=False)
