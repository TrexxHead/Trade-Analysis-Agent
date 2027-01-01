"""Strategy-scope lifecycle (K01): DISCOVERED -> HISTORICAL_VALIDATION -> SHADOW -> QUALIFIED -> APPROVED,
plus QUARANTINED and RETIRED.

* A scope is one setup (built-in, research preset, yours or Kora-made) on one instrument.
* Kora may qualify, quarantine and retire automatically. Only a person (actor 'user', via the hub)
  can approve - and only a QUALIFIED scope, for the exact rules VERSION that was qualified.
* Approvals expire (APPROVAL_MAX_DAYS). Editing a strategy's rules makes a new version that needs
  its own approval. An approval earned on an older simulator version no longer counts.
* Experimental exceptions let you watch an unapproved setup (WATCH, demo/paper only) for a limited
  time, with a reason. They never make anything eligible.
* State is derived from the append-only event log; nothing is rewritten.
"""
from __future__ import annotations

import hashlib
import inspect
import json
from datetime import datetime, timedelta, timezone

from src.governance import ledger as L
from src.governance import policy as P
from src.sim.engine import ENGINE_VERSION


def scope_of(setup: str, code: str) -> str:
    return f"{setup}|{code}"


def split(scope: str) -> tuple[str, str]:
    s, _, c = scope.rpartition("|")
    return s, c


# ------------------------------------------------------------------ versions
_SRC_HASH: dict = {}


def _module_hash(mod) -> str:
    k = mod.__name__
    if k not in _SRC_HASH:
        _SRC_HASH[k] = hashlib.sha256(inspect.getsource(mod).encode()).hexdigest()[:10]
    return _SRC_HASH[k]


def rules_of(conn, setup: str, settings: dict | None = None):
    """The rule definition a setup's version hash is computed from (stored in the version registry)."""
    if setup.startswith("my:kora_"):
        from src.analyst import autopilot as AP
        st = AP.by_id(conn).get(setup[3:]) or {}
        return st.get("params") or st.get("rules") or st
    if setup.startswith("my:"):
        from src.analyst import strategies as ST
        from src.analyst.config import get_settings
        st = ST.by_id(settings or get_settings(conn)).get(setup[3:]) or {}
        return {k: st.get(k) for k in ("params", "rules", "kind", "exit")}
    if setup.startswith("res:"):
        from src.analyst import library as LIB
        return next((p for p in LIB.PRESETS if p.get("id") == setup[4:]), {})
    from src.analyst import setups as S
    return {"module": "src/analyst/setups.py", "detector": setup, "source_hash": _module_hash(S)}


def version_of(conn, setup: str, settings: dict | None = None) -> str:
    """A rule hash for the setup as it is now. Editing the rules changes the version."""
    try:
        if setup.startswith(("my:", "res:")):
            return f"{setup}@{L.stable_hash(rules_of(conn, setup, settings))[:10]}"
        from src.analyst import setups as S
        return f"{setup}@{_module_hash(S)}"
    except Exception:
        return f"{setup}@unknown"


# ------------------------------------------------------------------ state
def state(conn, scope: str, now: datetime | None = None) -> dict:
    """Current lifecycle state of a scope, its active approval and active exception (if any)."""
    t = now or datetime.now(timezone.utc)
    evs = list(reversed(L.events(conn, scope, limit=1000)))           # oldest first
    st, approval, exception, history = P.SHADOW, None, None, []
    for e in evs:
        if e["kind"] in ("transition", "migration") and e["to_state"]:
            st = e["to_state"]
            approval = e if st == P.APPROVED else None
        elif e["kind"] == "exception":
            exception = e
        elif e["kind"] == "exception_revoked":
            exception = None
        history.append(e)
    if exception and exception.get("expires_at") and datetime.fromisoformat(exception["expires_at"]) <= t:
        exception = None
    return {"scope": scope, "state": st, "approval": approval, "exception": exception, "events": len(history),
            "last_event": evs[-1] if evs else None}


def _check(cur: str, new: str) -> None:
    if new not in P.TRANSITIONS.get(cur, set()):
        raise ValueError(f"not allowed: {cur} -> {new}")


def transition(conn, scope: str, new: str, actor: str, reason: str, evidence: dict | None = None,
               version_id: str | None = None, expires_at: str | None = None, now: datetime | None = None) -> str:
    cur = state(conn, scope, now)["state"]
    _check(cur, new)
    if new == P.APPROVED:
        raise ValueError("use approve() - approvals need a person and passing qualification")
    return L.add_event(conn, scope, "transition", actor, reason, to_state=new, from_state=cur, version_id=version_id,
                       evidence=evidence, expires_at=expires_at, now=now)


def qualify(conn, scope: str, now: datetime | None = None) -> dict:
    """Kora's automatic step: SHADOW -> QUALIFIED when the evidence passes every gate, QUALIFIED -> SHADOW
    when it no longer does. Returns the evidence report."""
    from src.governance import evidence as EV
    rep = EV.report(conn, scope)
    cur = state(conn, scope, now)["state"]
    setup, _ = split(scope)
    if cur == P.SHADOW and rep["qualifies"]:
        transition(conn, scope, P.QUALIFIED, "kora", "evidence passed every qualification gate; awaiting your review",
                   evidence=EV.compact(rep), version_id=version_of(conn, setup), now=now)
    elif cur == P.QUALIFIED and not rep["qualifies"]:
        transition(conn, scope, P.SHADOW, "kora", "evidence no longer passes: " + "; ".join(rep["failed"][:3]),
                   evidence=EV.compact(rep), now=now)
    return rep


def approve(conn, scope: str, reason: str, days: int = P.APPROVAL_MAX_DAYS, actor: str = "user",
            now: datetime | None = None) -> str:
    """Human first approval of one frozen version of one setup on one market."""
    from src.governance import evidence as EV
    if actor != "user":
        raise PermissionError("only a person can approve a strategy")
    st = state(conn, scope, now)
    if st["state"] != P.QUALIFIED:
        raise ValueError(f"only a QUALIFIED setup can be approved (this one is {st['state']})")
    rep = EV.report(conn, scope)
    if not rep["qualifies"]:
        raise ValueError("the evidence no longer passes: " + "; ".join(rep["failed"]))
    setup, _ = split(scope)
    t = now or datetime.now(timezone.utc)
    exp = (t + timedelta(days=max(1, min(int(days), P.APPROVAL_MAX_DAYS)))).isoformat()
    return L.add_event(conn, scope, "transition", "user", reason, to_state=P.APPROVED, from_state=P.QUALIFIED,
                       version_id=version_of(conn, setup), evidence=EV.compact(rep), expires_at=exp, now=now)


def revoke(conn, scope: str, reason: str, actor: str = "user", now: datetime | None = None) -> str:
    return transition(conn, scope, P.SHADOW, actor, reason, now=now)


def quarantine(conn, scope: str, reason: str, actor: str = "kora", evidence: dict | None = None,
               now: datetime | None = None) -> str:
    cur = state(conn, scope, now)["state"]
    if cur == P.QUARANTINED:
        return ""
    return transition(conn, scope, P.QUARANTINED, actor, reason, evidence=evidence, now=now)


def retire(conn, scope: str, reason: str, actor: str = "user", now: datetime | None = None) -> str:
    return transition(conn, scope, P.RETIRED, actor, reason, now=now)


def grant_exception(conn, scope: str, reason: str, days: int = 14, actor: str = "user",
                    now: datetime | None = None) -> str:
    """Your experimental exception: see this unapproved setup as WATCH (demo / paper only) until it expires."""
    if actor != "user":
        raise PermissionError("only a person can grant an exception")
    if state(conn, scope, now)["state"] in (P.QUARANTINED, P.RETIRED):
        raise ValueError("quarantined or retired setups can't be given an exception")
    t = now or datetime.now(timezone.utc)
    exp = (t + timedelta(days=max(1, min(int(days), P.EXCEPTION_MAX_DAYS)))).isoformat()
    setup, _ = split(scope)
    return L.add_event(conn, scope, "exception", "user", reason, version_id=version_of(conn, setup), expires_at=exp, now=now)


def revoke_exception(conn, scope: str, reason: str = "ended by you", now: datetime | None = None) -> str:
    return L.add_event(conn, scope, "exception_revoked", "user", reason, now=now)


def approval_problems(conn, scope: str, st: dict | None = None, now: datetime | None = None) -> list[str]:
    """Reason codes that stop an APPROVED scope's approval from applying right now."""
    st = st or state(conn, scope, now)
    a = st.get("approval")
    if st["state"] != P.APPROVED or not a:
        return ["SCOPE_NOT_APPROVED"]
    out = []
    t = now or datetime.now(timezone.utc)
    if a.get("expires_at") and datetime.fromisoformat(a["expires_at"]) <= t:
        out.append("APPROVAL_EXPIRED")
    setup, _ = split(scope)
    if a.get("version_id") and a["version_id"] != version_of(conn, setup):
        out.append("APPROVAL_VERSION_CHANGED")
    if a.get("engine_version") != ENGINE_VERSION:
        out.append("APPROVAL_ENGINE_CHANGED")
    return out


def watch_quarantine(conn, scope: str, now: datetime | None = None) -> str | None:
    """Automatic, suppress-only safety: quarantine an APPROVED scope whose compatible forward record turns."""
    from src.governance import evidence as EV
    if state(conn, scope, now)["state"] != P.APPROVED:
        return None
    rep = EV.report(conn, scope)
    why = None
    if rep["n"] >= P.QUARANTINE_MIN_N and (rep["mean_net_r"] or 0) < 0:
        why = f"net forward mean {rep['mean_net_r']:+.2f}R over {rep['n']} outcomes"
    elif rep["loss_streak"] >= P.QUARANTINE_STREAK:
        why = f"{rep['loss_streak']} losses in a row (a review trigger, not proof of decay)"
    if why:
        quarantine(conn, scope, "automatic: " + why, "kora", EV.compact(rep), now)
    return why


# ------------------------------------------------------------------ one-time migration
def migrate_legacy_playbook(conn) -> int:
    """Record (append-only) what the old playbook said, so nothing is silently lost, and make clear that
    no legacy 'live' entry is an approval under policy P1. Guarded by a kv flag; backs up first."""
    from src.store.db import kv_get, kv_set
    flag = "fix_governance_p1_done"
    if kv_get(conn, flag):
        return 0
    pb = kv_get(conn, "playbook", {}) or {}
    kv_set(conn, "playbook_backup_pre_p1", pb)
    n = 0
    for k, e in (pb.get("entries") or {}).items():
        st, by = e.get("status"), e.get("by")
        if st == "live":
            L.add_event(conn, k, "migration", "kora",
                        f"was LIVE under the legacy playbook (set by {by or 'unknown'} on {str(e.get('since'))[:10]}). "
                        "Legacy evidence predates the cost-aware simulator, so it is not an approval under policy P1: "
                        "it stays in shadow until fresh forward evidence qualifies it and you approve it.",
                        to_state=P.SHADOW, evidence={"legacy": e})
            n += 1
        elif st == "off":
            L.add_event(conn, k, "migration", "kora", f"switched OFF in the legacy playbook by {by or 'unknown'}",
                        to_state=None, evidence={"legacy": e})
            n += 1
    kv_set(conn, flag, {"at": L.now_iso(), "entries": n, "policy": P.POLICY_VERSION})
    return n


def board(conn, scopes: list[str], now: datetime | None = None) -> list[dict]:
    from src.governance import evidence as EV
    out = []
    for sc in scopes:
        st = state(conn, sc, now)
        rep = EV.report(conn, sc)
        out.append({**st, "evidence": rep, "problems": approval_problems(conn, sc, st, now) if st["state"] == P.APPROVED else []})
    return out


def dumps(x) -> str:
    return json.dumps(x, default=str)
