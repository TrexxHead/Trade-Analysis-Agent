"""S2.09: one outcome vocabulary for every signal, plan and decision.

A signal moves through these stages; each record gets exactly one label so screens, evidence and reviews count the
same thing. Only RESOLVED outcomes with a known cost are evidence. AMBIGUOUS (the stop and target were both inside one
bar, resolved stop-first) still count, but are reported separately. CENSORED records (the data stopped before the
trade could finish) never count.

    TRIGGER         a setup was detected (a candidate existed), with no live-eligible decision
    ELIGIBLE        the decision was ELIGIBLE_FOR_REVIEW (an intent a human could approve), not yet filled
    NO_FILL         a limit entry was never touched inside its fill window
    CANCELLED       withdrawn before a fill (paused, invalidated, re-decided out of eligibility, rejected input)
    EXPIRED_UNFILLED the decision's validity ran out with no fill (market entries that were never taken up)
    OPEN            filled and still running
    RESOLVED        filled and finished at stop, target or time limit
    AMBIGUOUS       resolved, but the bar that ended it contained both the stop and the target
    CENSORED        filled, but candles stopped (feed gap or end of data) before it could finish
"""
from __future__ import annotations

from datetime import datetime, timezone

TRIGGER, ELIGIBLE, NO_FILL, CANCELLED, EXPIRED_UNFILLED = "trigger", "eligible", "no_fill", "cancelled", "expired_unfilled"
OPEN, RESOLVED, AMBIGUOUS, CENSORED = "open", "resolved", "ambiguous", "censored"
ORDER = (TRIGGER, ELIGIBLE, NO_FILL, CANCELLED, EXPIRED_UNFILLED, OPEN, RESOLVED, AMBIGUOUS, CENSORED)
LABEL = {
    TRIGGER: "Setup seen (not eligible)", ELIGIBLE: "Eligible for review", NO_FILL: "Limit never filled",
    CANCELLED: "Cancelled before fill", EXPIRED_UNFILLED: "Expired unfilled", OPEN: "Open",
    RESOLVED: "Resolved", AMBIGUOUS: "Resolved (same-bar ambiguity)", CENSORED: "Data ended before finish",
}
EVIDENCE = (RESOLVED, AMBIGUOUS)          # the only labels evidence counts (and only with a known cost)
TERMINAL = (NO_FILL, CANCELLED, EXPIRED_UNFILLED, RESOLVED, AMBIGUOUS, CENSORED)


def _t(x):
    if not x:
        return None
    try:
        d = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def classify(rec: dict, now: datetime | None = None, data_end: str | None = None) -> str:
    """Label one record: a kora_plans row, a strategy signal or a decision row (any mix of their fields).

    `data_end` is the close time of the last candle available for the market; a filled, unfinished record whose
    candles ended (and the market is not simply still running) is CENSORED, not OPEN."""
    now = now or datetime.now(timezone.utc)
    status = (rec.get("engine_status") or rec.get("status") or "").lower()
    if rec.get("cancelled_at") or status in ("cancelled", "invalid", "paused"):
        return CANCELLED
    if status in ("won", "lost", "expired", "timeout", "resolved"):
        return AMBIGUOUS if rec.get("ambiguous") else RESOLVED
    if status in ("not_filled", "unfilled"):
        return NO_FILL
    if status == "censored":
        return CENSORED
    if rec.get("fill_time"):                               # filled and not finished
        end = _t(data_end)
        gap = rec.get("censor_after_s")
        if end is not None and gap is not None and (now - end).total_seconds() > float(gap):
            return CENSORED                                # candles stopped arriving while the trade was live
        return OPEN
    st = rec.get("decision_status") or (rec.get("status") if str(rec.get("status", "")).isupper() else None)
    vu = _t(rec.get("valid_until") or rec.get("expires_at"))
    if st == "ELIGIBLE_FOR_REVIEW":
        return EXPIRED_UNFILLED if vu is not None and vu < now else ELIGIBLE
    if status == "open" and vu is not None and vu < now and rec.get("entry_type") == "market":
        return EXPIRED_UNFILLED
    if status == "open":
        return ELIGIBLE if rec.get("eligible") else TRIGGER
    return TRIGGER


def counts(records: list[dict], now: datetime | None = None) -> dict:
    out = {k: 0 for k in ORDER}
    for r in records:
        out[classify(r, now)] += 1
    out["evidence"] = out[RESOLVED] + out[AMBIGUOUS]
    return out
