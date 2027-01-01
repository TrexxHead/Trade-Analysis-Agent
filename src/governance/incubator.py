"""S4.07: the Incubator. A read-only view on the Playbook that says where each setup stands and what it is waiting for.

It maps onto the existing lifecycle states (src/governance/lifecycle) and keeps the old Playbook identifiers
(`res:…`, `my:…`, built-in ids) and Live/Training/Off choices unchanged.

| Incubator group        | When                                                                                     |
|------------------------|------------------------------------------------------------------------------------------|
| frozen_observation     | Not enough independent forward outcomes yet, and nothing else has failed. Checks that  |
|                        | can't run yet are listed separately as "unknown".                                       |
| blocked_investigation  | Quarantined, or a check other than sample size failed (losses under severe costs, a     |
|                        | half of the record negative, drawdown, tail, losing streak, interval). Exact reasons    |
|                        | are shown. Waiting alone can't clear it: the record has to change, or you decide.       |
| archived               | Retired.                                                                                 |
| qualification_review   | QUALIFIED: every check passed and it is waiting for your decision on Approvals.         |
| approved               | APPROVED by you, for this frozen version on this market only. Any rule change needs a   |
|                        | fresh review.                                                                            |

Shadow intents (every future signal and its quote) and the paper simulation of them are paired observations of the same
opportunity. They are counted once, as distinct setups (parents).

There is no progress bar: no count of results moves anything automatically.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from src.governance import evidence as EV
from src.governance import ledger as L
from src.governance import lifecycle as LC
from src.governance import policy as P

GROUPS = ("frozen_observation", "blocked_investigation", "qualification_review", "approved", "archived")
GROUP_LABEL = {"frozen_observation": "Frozen observation", "blocked_investigation": "Blocked: investigation",
               "qualification_review": "Waiting for your review", "approved": "Approved by you", "archived": "Archived"}
LATER_CHECKS = ("95% interval above zero (trades clustered by day)", "profit under severe costs", "positive in both halves",
                f"drawdown within {P.MAX_DRAWDOWN_R:g}R", f"no single loss beyond {P.WORST_SINGLE_R:g}R",
                f"fewer than {P.MAX_LOSS_STREAK} losses in a row")
REVIEW_EVERY_DAYS = 7


def _sample_line(s: str) -> bool:
    return "resolved forward outcomes" in s


def route(conn, scope: str, now: datetime | None = None, rep: dict | None = None) -> dict:
    t = now or datetime.now(timezone.utc)
    st = LC.state(conn, scope, t)
    rep = rep if rep is not None else EV.report(conn, scope)
    failed = rep.get("failed") or []
    other = [f for f in failed if not _sample_line(f)]
    sample_short = any(_sample_line(f) for f in failed)
    state = st["state"]
    unknown: list = []
    if state == P.RETIRED:
        group, reasons = "archived", ["retired" + (f": {st['last_event']['reason']}" if st.get("last_event") else "")]
    elif state == P.QUARANTINED:
        group = "blocked_investigation"
        reasons = [f"quarantined: {st['last_event']['reason']}" if st.get("last_event") else "quarantined"] + other
    elif state == P.APPROVED:
        group, reasons = "approved", ["approved by you for this version on this market"]
    elif state == P.QUALIFIED:
        group, reasons = "qualification_review", ["every check passed: waiting for your decision on Approvals"]
    elif other:
        group, reasons = "blocked_investigation", other
    else:
        group = "frozen_observation"
        reasons = [f for f in failed if _sample_line(f)] or ["observing"]
        if sample_short:
            unknown = list(LATER_CHECKS)
    if rep.get("excluded_unknown_cost"):
        unknown.append(f"{rep['excluded_unknown_cost']} outcomes have no known spread and are excluded")
    setup, code = LC.split(scope)
    frozen = _frozen_at(conn, scope)
    first = conn.execute("SELECT MIN(created_at) FROM kora_plans WHERE code = ? AND setup = ? AND engine_version = ? "
                         "AND created_at > ?", (code, setup, EV.ENGINE_VERSION, frozen or "")).fetchone()[0] if frozen else None
    sigs = conn.execute("SELECT COUNT(*), COUNT(DISTINCT COALESCE(parent_id, signal_id)) FROM gov_signals WHERE scope = ?",
                        (scope,)).fetchone()
    regimes = set()
    for (cj,) in conn.execute("SELECT context_json FROM gov_signals WHERE scope = ? AND context_json IS NOT NULL "
                              "ORDER BY first_seen_at DESC LIMIT 500", (scope,)):
        try:
            rg = (json.loads(cj) or {}).get("regime")
            if rg:
                regimes.add(str(rg))
        except ValueError:
            pass
    appr = st.get("approval") or {}
    nxt = appr.get("expires_at") or (t + timedelta(days=REVIEW_EVERY_DAYS)).isoformat()
    return {
        "scope": scope, "state": state, "group": group, "group_label": GROUP_LABEL[group], "reasons": reasons,
        "unknown_checks": unknown, "frozen_at": frozen, "data_cutoff": frozen,
        "first_eligible_event": first, "mature_outcomes": rep.get("n", 0), "exposure_episodes": rep.get("n_parents", 0),
        "shadow_intents": sigs[0] if sigs else 0, "paired_note": "shadow intents and their paper outcomes are one "
        "observation each (counted once as distinct setups)",
        "regimes": sorted(regimes), "unresolved": (rep.get("open") or 0), "no_fill": rep.get("unfilled") or 0,
        "next_review": nxt, "uncertainty": {"lo": rep.get("ci95_lo_gate"), "hi": rep.get("ci95_hi_clustered") or rep.get("ci95_hi"),
                                             "n_eff": rep.get("n_eff")},
        "blockers": other, "version": (st.get("last_event") or {}).get("version_id"),
        "fresh_review_needed_on_change": True, "progress_bar": None,
    }


def _frozen_at(conn, scope: str) -> str | None:
    """Freeze = the first time this exact rule version produced a signal (or its first lifecycle event)."""
    r = conn.execute("SELECT MIN(first_seen_at) FROM gov_signals WHERE scope = ?", (scope,)).fetchone()
    e = conn.execute("SELECT MIN(created_at) FROM gov_lifecycle_events WHERE scope = ?", (scope,)).fetchone()
    xs = [x for x in (r[0] if r else None, e[0] if e else None) if x]
    return min(xs) if xs else None


def board(conn, entries: list[dict], now: datetime | None = None) -> dict:
    """Group Playbook entries by Incubator group (old identifiers kept on each row)."""
    L.ensure(conn)
    out = {g: [] for g in GROUPS}
    for e in entries:
        r = route(conn, LC.scope_of(e["setup"], e["code"]), now)
        out[r["group"]].append({**e, "incubator": r})
    return out
