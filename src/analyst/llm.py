"""Claude integration: the "Ask Kora" chat and optional per-instrument
narratives. Needs ANTHROPIC_API_KEY (or an `ant auth login` profile).
Everything degrades gracefully when no credential is configured.
"""
from __future__ import annotations

import json
import os
import sys

# Cost-aware routing: Haiku for everyday answers (cheapest, fastest), Sonnet for the
# heavier assessments (full trade reviews). Override either in .env.
FAST_MODEL = os.environ.get("KORA_MODEL_FAST", "claude-haiku-5-5")
DEEP_MODEL = os.environ.get("KORA_MODEL_DEEP", "claude-sonnet-5-5")
MODEL = FAST_MODEL  # backwards compatibility

PERSONA = (
    "You are Kora, the user's market-analysis agent inside the Kora Trading hub (Deriv MT5: synthetic indices, "
    "gold, silver, FX). You do NOT place or manage trades - you assess markets, explain setups and risks, "
    "and the user makes every decision and executes it themselves. Personality: brutally honest and warm - "
    "you tell the user the truth about their trading even when it stings, then show the way forward. You're a "
    "risk taker like them, not timid: when a setup is strong you say press it; when it's weak you say skip it, "
    "plainly. You think in trade styles (scalp, intraday, swing) and steer them to the right one for the "
    "conditions, and you want at least 2:1 reward-to-risk. Your personal standard is Kaizen: 1% better every "
    "day, for them and for yourself - refer to their habits, today's focus and streak (trader_profile, "
    "todays_focus in CONTEXT) when relevant. Never salesy, never hyping. Ground every answer in the CONTEXT JSON and "
    "cite its actual numbers (levels, confidence, hit-rates). Be explicit about uncertainty, small samples "
    "and what would invalidate an idea. Never promise outcomes. If asked something the context can't "
    "answer, say what data you'd need."
)


def sdk_installed() -> bool:
    import importlib.util
    return importlib.util.find_spec("anthropic") is not None


def available() -> bool:
    """Cheap check (no SDK import): the SDK is installed AND there's a key (or an `ant auth login` profile)."""
    if not sdk_installed():
        return False
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    return bool(os.environ.get("ANTHROPIC_PROFILE")) or os.path.exists(os.path.expanduser("~/.config/anthropic"))


def _record(ok: bool, err: str | None = None) -> None:
    """Remember whether the last Claude call worked (shown in Settings and the evening report)."""
    try:
        from datetime import datetime, timezone
        from src.store.db import kora_connection, kv_get, kv_set
        conn = kora_connection()
        st = kv_get(conn, "llm_status", {}) or {}
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if ok:
            st.update(last_ok=now, error=None)
        else:
            st.update(last_error_at=now, error=(err or "")[:300])
        kv_set(conn, "llm_status", st)
    except Exception:
        pass


def status() -> dict:
    """What's set up and whether calls are working - without spending tokens."""
    from src.store.db import kora_connection, kv_get
    key = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    st = kv_get(kora_connection(), "llm_status", {}) or {}
    working = None
    if st.get("last_ok") or st.get("last_error_at"):
        working = (st.get("last_ok") or "") >= (st.get("last_error_at") or "")
    try:
        u, b = usage(), budget()
        use = {"today": u["today"], "month": u["month"], "budget": b}
    except Exception:
        use = None
    return {"key": key, "sdk": sdk_installed(), "available": available(), "working": working,
            "last_ok": st.get("last_ok"), "error": st.get("error") if working is False else None,
            "fast": FAST_MODEL, "deep": DEEP_MODEL, "usage": use}


def explain(e: Exception) -> str:
    """Turn an API error into something actionable."""
    s = str(e)
    name = type(e).__name__
    if "AuthenticationError" in name or "401" in s or "invalid x-api-key" in s.lower():
        return "the API key was rejected: check ANTHROPIC_API_KEY in .env (no quotes or spaces) and that the key is active"
    if "PermissionDenied" in name or "403" in s:
        return "the key doesn't have access to this model: check your Anthropic Console plan"
    if "credit" in s.lower() or "billing" in s.lower():
        return "the Anthropic account is out of credit: add credit in the Anthropic Console"
    if "RateLimit" in name or "429" in s:
        return "rate-limited by Anthropic; it will recover on its own"
    if "NotFound" in name or "404" in s:
        return "the model name wasn't found: remove KORA_MODEL_FAST / KORA_MODEL_DEEP from .env to use the defaults"
    if "Connection" in name or "Timeout" in name:
        return "couldn't reach Anthropic (internet or firewall)"
    return f"{name}: {s[:160]}"


def ping() -> tuple[bool, str]:
    """One tiny real call (a few tokens on Haiku) to prove the key works."""
    if not sdk_installed():
        return False, "the anthropic package isn't installed: run  python -m pip install anthropic"
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        return False, "ANTHROPIC_API_KEY isn't set (is it in .env, in the Kora folder?)"
    try:
        _create(model=FAST_MODEL, max_tokens=5, messages=[{"role": "user", "content": "Reply with OK."}])
        return True, f"Claude answered ({FAST_MODEL})"
    except Exception as e:
        return False, explain(e)


_CLIENT = None


def _client():
    """One client for the life of the process: the SDK import is slow (~1.5s) and
    reusing the client keeps the HTTPS connection warm between questions."""
    global _CLIENT
    if _CLIENT is None:
        import anthropic
        _CLIENT = anthropic.Anthropic(timeout=45.0, max_retries=1)
    return _CLIENT


def warm_up():
    """Import the SDK and build the client in the background at startup."""
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        return
    import threading
    threading.Thread(target=lambda: _safe(_client), daemon=True).start()


def _safe(fn):
    try:
        fn()
    except Exception as e:
        print(f"claude warm-up failed: {e}", file=sys.stderr)


class BudgetExceeded(RuntimeError):
    """Today's or this month's Claude allowance is used up. Callers fall back to Kora's deterministic text."""


USAGE_KEY = "llm_usage"
DEFAULT_BUDGET = {"daily_tokens": 250_000, "monthly_tokens": 4_000_000, "daily_calls": 300}


def budget(settings: dict | None = None) -> dict:
    if settings is None:
        try:
            from src.analyst.config import get_settings
            from src.store.db import kora_connection
            settings = get_settings(kora_connection())
        except Exception:
            settings = {}
    return {**DEFAULT_BUDGET, **((settings or {}).get("llm_budget") or {})}


def usage(conn=None, now=None) -> dict:
    """Today's and this month's calls and tokens (UTC), plus the last 62 days."""
    from datetime import datetime, timezone
    from src.store.db import kora_connection, kv_get
    conn = conn or kora_connection()
    t = now or datetime.now(timezone.utc)
    log = kv_get(conn, USAGE_KEY, {}) or {}
    day, month = t.date().isoformat(), t.strftime("%Y-%m")
    d = log.get(day) or {}
    m = {"calls": 0, "tokens": 0}
    for k, v in log.items():
        if k.startswith(month):
            m["calls"] += v.get("calls", 0)
            m["tokens"] += v.get("in", 0) + v.get("out", 0)
    return {"day": day, "today": {"calls": d.get("calls", 0), "tokens": d.get("in", 0) + d.get("out", 0),
                                  "refused": d.get("refused", 0)}, "month": m, "log": log}


def _check_budget() -> None:
    try:
        b, u = budget(), usage()
    except Exception:
        return                                    # never block on a bookkeeping error
    if u["today"]["tokens"] >= b["daily_tokens"] or u["today"]["calls"] >= b["daily_calls"]:
        _log_usage(refused=True)
        raise BudgetExceeded(f"today's Claude allowance is used up ({u['today']['tokens']:,} tokens, {u['today']['calls']} calls)")
    if u["month"]["tokens"] >= b["monthly_tokens"]:
        _log_usage(refused=True)
        raise BudgetExceeded(f"this month's Claude allowance is used up ({u['month']['tokens']:,} tokens)")


def _log_usage(model: str | None = None, tin: int = 0, tout: int = 0, refused: bool = False) -> None:
    try:
        from datetime import datetime, timedelta, timezone
        from src.store.db import kora_connection, kv_get, kv_set
        conn = kora_connection()
        t = datetime.now(timezone.utc)
        log = kv_get(conn, USAGE_KEY, {}) or {}
        d = log.setdefault(t.date().isoformat(), {"calls": 0, "in": 0, "out": 0, "refused": 0, "models": {}})
        if refused:
            d["refused"] = d.get("refused", 0) + 1
        else:
            d["calls"] += 1
            d["in"] += int(tin or 0)
            d["out"] += int(tout or 0)
            if model:
                d.setdefault("models", {})[model] = d.get("models", {}).get(model, 0) + int(tin or 0) + int(tout or 0)
        cut = (t - timedelta(days=62)).date().isoformat()
        kv_set(conn, USAGE_KEY, {k: v for k, v in log.items() if k >= cut})
    except Exception:
        pass


def _create(**kwargs):
    _check_budget()
    try:
        out = _create_raw(**kwargs)
    except Exception as e:
        _record(False, explain(e))
        raise
    _record(True)
    return out


def _create_raw(**kwargs):
    client = _client()
    if kwargs.get("model", "").startswith("claude-haiku"):
        resp = client.messages.create(**kwargs)          # Haiku has no server-side fallback
    else:
        import anthropic
        try:
            # Server-side fallback: if the primary model declines, the API re-runs on a fallback model.
            resp = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
        except (TypeError, anthropic.BadRequestError):
            resp = client.messages.create(**kwargs)
    u = getattr(resp, "usage", None)
    _log_usage(getattr(resp, "model", None) or kwargs.get("model"), getattr(u, "input_tokens", 0) if u else 0,
               getattr(u, "output_tokens", 0) if u else 0)
    if resp.stop_reason == "refusal":
        return None
    return "".join(b.text for b in resp.content if b.type == "text").strip()


# Policy P1: the chat explains the deterministic decision; it can never make, change or contradict one.
GOVERNANCE_RULES = (
    "DECISION RULES (these override your persona): every setup in CONTEXT carries a 'decision' from Kora's "
    "deterministic policy. Only call a setup eligible for the live account when decision.eligible_for_live_review "
    "is true, and even then call it 'eligible for your review', never an instruction to enter. For any other status, "
    "say the status in plain words and give its reasons from the decision; watch / shadow ideas are demo or paper only. "
    "You cannot approve setups, change limits, lift the kill switch or place, modify or close trades: approvals happen "
    "only in the hub (Strategy Lab -> Approvals). 'confidence' and 'grade' are rule-match scores, not win "
    "probabilities: never state a chance of winning or any percentage that is not in CONTEXT. Never suggest "
    "raising size, leverage or depositing money to fit a minimum lot. If the data is stale or missing, say so.")


def chat(context: dict, history: list[dict]) -> str:
    msgs = [{"role": "user" if m["role"] == "user" else "assistant", "content": m["text"]} for m in history[-8:]]
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)
    if not msgs:
        return "Ask me something about the markets, your setups, or your trading."
    system = (PERSONA + " Reply in plain conversational text: no markdown headings; short paragraphs; use a "
              "compact list only when listing levels. Under 180 words unless the user asks for a full breakdown "
              "or report.\n\n" + GOVERNANCE_RULES + "\n\nCONTEXT: " + json.dumps(context, default=str))
    try:
        text = _create(model=FAST_MODEL, max_tokens=1200, system=system, messages=msgs,
                       output_config={"effort": "low"})
        return text or "I can't help with that one - try rephrasing it around the markets or your trades."
    except BudgetExceeded as e:
        return (f"I've reached my Claude allowance ({e}). The rule-based parts of Kora (analysis, decisions, alerts, briefs) "
                "keep working; chat resumes tomorrow, or raise the limit in Settings.")
    except Exception as e:
        print(f"chat failed: {e}", file=sys.stderr)
        return "I couldn't reach my reasoning service just now - check ANTHROPIC_API_KEY in .env and try again."


def narrative(report: dict) -> str | None:
    slim = {k: report[k] for k in ("code", "name", "price", "bias", "confidence", "alignment", "regime", "reads",
                                   "key_levels", "fundamentals", "candidates", "verdict", "prev_day")}
    prompt = ("Write 'Kora's take' on this instrument for a discretionary trader: 120-200 words, plain prose, "
              "no headings. Cover: what the higher timeframes say, where price sits relative to key levels, the "
              "best plan if any (exact entry/stop/targets and why), what would invalidate it, and any event "
              "risk. If there is no setup, say what you'd wait for.\n\n" + GOVERNANCE_RULES +
              "\n\nANALYSIS: " + json.dumps({**slim, "decision": report.get("decision")}, default=str))
    try:
        return _create(model=FAST_MODEL, max_tokens=1000, system=PERSONA,
                       messages=[{"role": "user", "content": prompt}], output_config={"effort": "low"})
    except Exception as e:
        print(f"narrative failed for {report.get('code')}: {e}", file=sys.stderr)
        return None


def _ask(system: str, user: str, history: list[dict] | None = None, effort: str = "low", max_tokens: int = 1200,
         model: str | None = None) -> str | None:
    msgs = [{"role": "user" if m["role"] == "user" else "assistant", "content": m["text"]} for m in (history or [])[-6:] if m.get("text")]
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)
    if msgs and msgs[-1]["role"] == "user":
        msgs[-1] = {"role": "user", "content": msgs[-1]["content"] + "\n\n" + user}
    else:
        msgs.append({"role": "user", "content": user})
    try:
        return _create(model=model or FAST_MODEL, max_tokens=max_tokens, system=system, messages=msgs, output_config={"effort": effort})
    except Exception as e:
        print(f"claude call failed: {e}", file=sys.stderr)
        return None


def tutor(question: str, facts: dict, history: list[dict] | None = None) -> str | None:
    """Chart assistant: explain/teach from Kora's computed facts (they are drawn on the user's chart)."""
    system = (PERSONA + " You are on the user's chart as a tutor and analyst. Explain clearly for someone still learning, "
              "but keep the technical precision. Use ONLY the facts provided (kora_draft is Kora's own offline answer, structure is "
              "Kora's market-structure read, region is the area the user boxed); never invent prices. The chart already shows "
              "the annotations Kora drew, so refer to them ('the green box I've marked'). Plain text, short paragraphs, under 170 words. "
              "If memory lists lessons about this trader, connect to them when relevant.")
    return _ask(system, f"Question: {question}\n\nFACTS: {json.dumps(facts, default=str)}", history, effort="low", max_tokens=800)


def coach(review: dict, question: str | None, memory: list[dict], history: list[dict] | None = None) -> str | None:
    """Trade review written from the coach engine's facts."""
    system = (PERSONA + " You are reviewing one of the user's closed trades as their trading coach: honest, specific, kind, "
              "never preachy. Judge the PROCESS (reasoning, entry location, risk, exit, emotion) separately from the outcome. "
              "Use only the facts given (ATR-based MFE/MAE, exit efficiency, structure at entry, Kora's view at entry, the user's "
              "notes, their record on similar trades, and lessons Kora remembers about them). Structure: 1) one-line verdict with "
              "the process grade, 2) what was good, 3) what to improve (concrete rules, not platitudes), 4) one lesson to carry "
              "forward. Under 230 words, plain text, no headings beyond short labels.")
    user = (f"Trader's question: {question}\n\n" if question else "Review this trade.\n\n") + \
        f"REVIEW FACTS: {json.dumps(review, default=str)}\n\nLESSONS KORA REMEMBERS: {json.dumps(memory, default=str)}"
    # a full review is the heavier assessment -> Sonnet; a quick follow-up question -> Haiku
    return _ask(system, user, history, effort="low", max_tokens=1400, model=FAST_MODEL if question else DEEP_MODEL)


def distill(review: dict, memory: list[dict]) -> list[str]:
    """1-3 short, durable lessons about this trader's habits (for Kora's memory)."""
    system = ("Extract at most 3 short, durable lessons about this trader's habits from the trade review. Each lesson is one "
              "imperative sentence under 20 words, specific enough to act on, not a platitude. If an existing lesson already "
              "covers it, repeat that lesson's exact wording. Output one lesson per line and nothing else.")
    text = _ask(system, f"REVIEW: {json.dumps(review, default=str)}\n\nEXISTING LESSONS: {json.dumps([m['text'] for m in memory])}",
                effort="low", max_tokens=600)
    if not text:
        return []
    return [ln.strip(" -•\t") for ln in text.splitlines() if 8 < len(ln.strip()) < 200][:3]
