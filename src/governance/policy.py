"""Decision policy: the one vocabulary shared by the hub, Telegram, briefs and chat.

Everything here is deterministic. Claude may explain a decision; it can never
create, change or override one.
"""
from __future__ import annotations

from src.sim.engine import ENGINE_VERSION

POLICY_VERSION = "P1-2026.12"
FEATURE_SCHEMA_VERSION = "ctx-1"

# ---- decision statuses (most to least restrictive)
DATA_UNAVAILABLE = "DATA_UNAVAILABLE"
EXPIRED = "EXPIRED"
INVALIDATED = "INVALIDATED"
NOT_ELIGIBLE = "NOT_ELIGIBLE"
NO_SETUP = "NO_SETUP"
WATCH = "WATCH"
WAIT_FOR_CONFIRMATION = "WAIT_FOR_CONFIRMATION"
ELIGIBLE_FOR_REVIEW = "ELIGIBLE_FOR_REVIEW"
POSITION_REVIEW = "POSITION_REVIEW"

STATUSES = (DATA_UNAVAILABLE, EXPIRED, INVALIDATED, NOT_ELIGIBLE, NO_SETUP, WATCH, WAIT_FOR_CONFIRMATION,
            ELIGIBLE_FOR_REVIEW, POSITION_REVIEW)
SEVERITY = {s: i for i, s in enumerate(STATUSES)}          # lower = more restrictive

LABEL = {
    DATA_UNAVAILABLE: "Data unavailable", EXPIRED: "Expired", INVALIDATED: "Invalidated", NOT_ELIGIBLE: "Not eligible",
    NO_SETUP: "No setup", WATCH: "Watch only", WAIT_FOR_CONFIRMATION: "Wait for confirmation",
    ELIGIBLE_FOR_REVIEW: "Eligible for review", POSITION_REVIEW: "Position review",
}
TONE = {DATA_UNAVAILABLE: "r", EXPIRED: "b", INVALIDATED: "r", NOT_ELIGIBLE: "r", NO_SETUP: "b", WATCH: "a",
        WAIT_FOR_CONFIRMATION: "a", ELIGIBLE_FOR_REVIEW: "g", POSITION_REVIEW: "a"}

# ---- reason codes -> (status this reason forces, plain message)
R = {
    "KILL_SWITCH": (NOT_ELIGIBLE, "Kill switch is on: nothing is presented as eligible."),
    "DATA_SIMULATED": (DATA_UNAVAILABLE, "Prices are simulated (KORA_DATA_SOURCE=sim), not a market."),
    "DATA_FALLBACK_FEED": (WATCH, "Your MT5 terminal is down, so prices come from the Deriv fallback feed: entries and "
                                  "spreads may differ from your broker's quotes. Watch only until MT5 is back."),
    "DATA_NO_QUOTE": (DATA_UNAVAILABLE, "No live quote for this market."),
    "DATA_STALE_QUOTE": (DATA_UNAVAILABLE, "The last quote is too old to act on."),
    "DATA_STALE_BARS": (DATA_UNAVAILABLE, "The newest candle is too old: the feed may have stopped."),
    "DATA_SERVICE_STALE": (DATA_UNAVAILABLE, "Kora's scan loop has not run recently."),
    "MARKET_CLOSED": (NOT_ELIGIBLE, "This market is closed."),
    "SIGNAL_EXPIRED": (EXPIRED, "The plan's validity window has passed."),
    "PRICE_THROUGH_STOP": (INVALIDATED, "Price is already through the plan's stop."),
    "GEOMETRY_INVALID": (INVALIDATED, "Stop or target is on the wrong side of the entry."),
    "LATE_ENTRY": (NOT_ELIGIBLE, "Price has run too far from the entry: chasing it changes the trade."),
    "SCOPE_OFF": (NOT_ELIGIBLE, "You switched this setup off for this market."),
    "SCOPE_QUARANTINED": (NOT_ELIGIBLE, "This setup is quarantined for this market."),
    "SCOPE_RETIRED": (NOT_ELIGIBLE, "This setup is retired for this market."),
    "SCOPE_NOT_APPROVED": (WATCH, "Not approved for this market: shadow tracking only."),
    "APPROVAL_EXPIRED": (WATCH, "The approval for this setup has expired: review it again."),
    "APPROVAL_VERSION_CHANGED": (WATCH, "The setup's rules changed since approval: the new version needs its own approval."),
    "APPROVAL_ENGINE_CHANGED": (WATCH, "The evidence behind the approval came from an older simulator version."),
    "EXCEPTION_WATCH_ONLY": (WATCH, "Your experimental exception: watch / demo only, not approved."),
    "VARIANT_UNVALIDATED": (WATCH, "This is a precision (lower-timeframe) variant: its own evidence doesn't exist yet."),
    "CONFIRMATION_INCOMPLETE": (WAIT_FOR_CONFIRMATION, "The setup's confirmation isn't complete yet."),
    "COST_UNKNOWN": (NOT_ELIGIBLE, "Spread unknown: the cost of this trade can't be checked."),
    "COST_SPREAD_HIGH": (NOT_ELIGIBLE, "The spread is too large a share of the stop."),
    "COST_RR_TOO_LOW": (NOT_ELIGIBLE, "After costs the reward:risk is below the policy minimum."),
    "SIZE_UNKNOWN": (NOT_ELIGIBLE, "Account equity or broker contract details are missing: size can't be checked."),
    "SIZE_MIN_LOT_EXCEEDS_CAP": (NOT_ELIGIBLE, "The broker's minimum size risks more than your cap on this stop."),
    "MARGIN_INSUFFICIENT": (NOT_ELIGIBLE, "Not enough free margin."),
    "ACCOUNT_UNKNOWN": (NOT_ELIGIBLE, "Kora can't confirm which account (live or demo) these figures are from."),
    "ACCOUNT_STALE": (NOT_ELIGIBLE, "Account figures are out of date."),
    "ACCOUNT_DEMO_ONLY": (NOT_ELIGIBLE, "Kora is reading the demo terminal while your live account is expected."),
    "RISK_EXISTING_POSITION": (NOT_ELIGIBLE, "You already have a position in this market."),
    "RISK_CORRELATED": (NOT_ELIGIBLE, "You already hold correlated exposure in the same direction."),
    "RISK_TOO_MANY_OPEN": (NOT_ELIGIBLE, "You're at the policy limit for open positions."),
    "RISK_DAILY_LIMIT": (NOT_ELIGIBLE, "You've reached your daily limit of live-account reviews."),
    "RISK_COOLDOWN": (NOT_ELIGIBLE, "Cooldown: this market and direction was flagged for review recently."),
    "RISK_LOSS_COOLDOWN": (NOT_ELIGIBLE, "Your cooldown after a losing trade is running (you switched this on)."),
    "RISK_DRAWDOWN_PAUSE": (NOT_ELIGIBLE, "Your live account is at or past your drawdown limit (deposits and withdrawals "
                            "excluded): new setups are paused until it recovers. Position warnings still work."),
    "CONTRACT_UNKNOWN": (NOT_ELIGIBLE, "Broker contract details (tick value, lot step, minimum lot) are missing."),
    "DATA_ABNORMAL_BAR": (WATCH, "The last finished candle is far outside this market's own range history (a spike "
                          "or a feed fault): watch until the next candle confirms it."),
    "MODEL_STALE": (NOT_ELIGIBLE, "Kora's calibration is out of date, so its confidence figures may be too."),
    "CALENDAR_STALE": (NOT_ELIGIBLE, "The economic calendar is out of date: news risk can't be checked."),
    "NEWS_IMMINENT": (NOT_ELIGIBLE, "High-impact news for this market is due soon."),
    # Atlas (veto mode only, which you switch on): a downgrade to Watch, never an upgrade
    "AGENT_OBJECTION": (WATCH, "Atlas, the independent reviewer, objects: watch only."),
    # independent review policy (S1): only when you require reviews, or in veto mode for conflicts
    "REVIEW_UNAVAILABLE": (WATCH, "A required independent review is missing, timed out or expired: watch only. "
                                  "A missing review is never counted as agreement."),
    "REVIEW_CONFLICT": (WATCH, "Kora and Atlas disagree on something critical that isn't resolved: watch only until it's checked."),
    "REVIEW_NOT_INDEPENDENT": (WATCH, "The reviewer helped design this setup, so its review isn't independent: it needs your "
                                      "separate review."),
}

# S1: every reason belongs to one dimension. The visible decision is derived from the dimensions (the most
# restrictive state wins), so no score, vote or return can bypass a blocker in any one of them.
DIMENSIONS = ("control", "feed", "maturity", "trigger", "account", "review")
DIMENSION_LABEL = {"control": "Controls", "feed": "Feed health", "maturity": "Strategy maturity", "trigger": "Current trigger",
                   "account": "Account feasibility", "review": "Independent review"}
DIMENSION_OF = {
    "KILL_SWITCH": "control",
    "DATA_SIMULATED": "feed", "DATA_FALLBACK_FEED": "feed", "DATA_NO_QUOTE": "feed", "DATA_STALE_QUOTE": "feed",
    "DATA_STALE_BARS": "feed", "DATA_SERVICE_STALE": "feed", "MARKET_CLOSED": "feed", "CALENDAR_STALE": "feed",
    "MODEL_STALE": "feed", "DATA_ABNORMAL_BAR": "feed",
    "SCOPE_OFF": "maturity", "SCOPE_QUARANTINED": "maturity", "SCOPE_RETIRED": "maturity", "SCOPE_NOT_APPROVED": "maturity",
    "APPROVAL_EXPIRED": "maturity", "APPROVAL_VERSION_CHANGED": "maturity", "APPROVAL_ENGINE_CHANGED": "maturity",
    "EXCEPTION_WATCH_ONLY": "maturity", "VARIANT_UNVALIDATED": "maturity",
    "SIGNAL_EXPIRED": "trigger", "PRICE_THROUGH_STOP": "trigger", "GEOMETRY_INVALID": "trigger", "LATE_ENTRY": "trigger",
    "CONFIRMATION_INCOMPLETE": "trigger", "NEWS_IMMINENT": "trigger",
    "COST_UNKNOWN": "account", "COST_SPREAD_HIGH": "account", "COST_RR_TOO_LOW": "account", "SIZE_UNKNOWN": "account",
    "SIZE_MIN_LOT_EXCEEDS_CAP": "account", "MARGIN_INSUFFICIENT": "account", "ACCOUNT_UNKNOWN": "account",
    "ACCOUNT_STALE": "account", "ACCOUNT_DEMO_ONLY": "account", "RISK_EXISTING_POSITION": "account",
    "RISK_CORRELATED": "account", "RISK_TOO_MANY_OPEN": "account", "RISK_DAILY_LIMIT": "account", "RISK_COOLDOWN": "account",
    "RISK_LOSS_COOLDOWN": "account", "CONTRACT_UNKNOWN": "account", "RISK_DRAWDOWN_PAUSE": "account",
    "AGENT_OBJECTION": "review", "REVIEW_UNAVAILABLE": "review", "REVIEW_CONFLICT": "review",
    "REVIEW_NOT_INDEPENDENT": "review",
}

HARD_FLOORS = {          # settings can tighten these, never loosen past them
    "max_quote_age_s": (30, 900),
    "max_bar_age_mult": (1.5, 4.0),         # x the timeframe
    "max_spread_frac": (0.02, 0.35),
    "min_net_rr": (0.8, 5.0),
    "late_entry_frac": (0.1, 0.5),
    "news_guard_min": (15, 240),
    "calendar_max_age_h": (6, 72),
    "account_max_age_s": (60, 1800),
    "max_open_positions": (1, 10),
    "service_max_age_mult": (1.5, 6.0),
    "max_reviews_day": (1, 12),            # live-account reviews per day (from notify.max_setups_day)
    "cooldown_h": (1, 48),                 # per market + direction (from notify.cooldown_hours)
    "loss_cooldown_h": (0, 72),            # opt-in: pause after a losing live trade (0 = off)
    "drawdown_pause_pct": (0, 50),         # opt-in: pause new setups at this % below the flow-adjusted high (0 = off)
    "model_max_age_days": (3, 30),         # calibration older than this blocks actionability
}
DEFAULTS = {
    "kill_switch": False, "max_quote_age_s": 300, "max_bar_age_mult": 2.5, "max_spread_frac": 0.15, "min_net_rr": 1.0,
    "late_entry_frac": 1 / 3, "news_guard_min": 60, "calendar_max_age_h": 36, "account_max_age_s": 900,
    "max_open_positions": 3, "service_max_age_mult": 3.0, "notify_exceptions": True,
    "max_reviews_day": 4, "cooldown_h": 6, "loss_cooldown_h": 0, "model_max_age_days": 14,
    "drawdown_pause_pct": 0,
}

# Markets whose prices tend to move together; same-direction positions count as one exposure.
CORRELATED = [{"XAUUSD", "XAGUSD", "XPTUSD"}, {"EURUSD", "GBPUSD"}, {"US30", "NAS100", "US500"}]

# Lifecycle
DISCOVERED, HISTORICAL_VALIDATION, SHADOW, QUALIFIED, APPROVED, QUARANTINED, RETIRED = (
    "DISCOVERED", "HISTORICAL_VALIDATION", "SHADOW", "QUALIFIED", "APPROVED", "QUARANTINED", "RETIRED")
STATES = (DISCOVERED, HISTORICAL_VALIDATION, SHADOW, QUALIFIED, APPROVED, QUARANTINED, RETIRED)
TRANSITIONS = {
    DISCOVERED: {HISTORICAL_VALIDATION, SHADOW, RETIRED, QUARANTINED},
    HISTORICAL_VALIDATION: {SHADOW, RETIRED, QUARANTINED},
    SHADOW: {QUALIFIED, RETIRED, QUARANTINED, SHADOW},
    QUALIFIED: {APPROVED, SHADOW, RETIRED, QUARANTINED},
    APPROVED: {SHADOW, QUARANTINED, RETIRED},
    QUARANTINED: {SHADOW, RETIRED},
    RETIRED: {SHADOW},
}

# Qualification policy (review gates, not proof). See docs/governance/README.md.
REVIEW_MIN_N = 30            # resolved forward outcomes before a review can even start
APPROVAL_MAX_DAYS = 90       # approvals expire and must be renewed
EXCEPTION_MAX_DAYS = 30
MAX_DRAWDOWN_R = 10.0
WORST_SINGLE_R = -3.0
MAX_LOSS_STREAK = 8
QUARANTINE_MIN_N = 20        # approved scope: negative net mean after this many -> quarantine
QUARANTINE_STREAK = 6        # ...or this many losses in a row (triggers review, not proof of decay)


def setting(gov: dict | None, key: str):
    v = (gov or {}).get(key, DEFAULTS[key])
    if key in HARD_FLOORS:
        lo, hi = HARD_FLOORS[key]
        try:
            v = float(v)
        except (TypeError, ValueError):
            v = DEFAULTS[key]
        # loosening direction differs per key: clamp to the allowed band
        v = min(max(v, lo), hi)
    return v


def reason(code: str, detail: str | None = None) -> dict:
    status, msg = R[code]
    return {"code": code, "status": status, "message": msg + (f" ({detail})" if detail else "")}


def worst(reasons: list[dict], default: str) -> str:
    if not reasons:
        return default
    return min((r["status"] for r in reasons), key=lambda s: SEVERITY[s])


def versions() -> dict:
    return {"policy_version": POLICY_VERSION, "engine_version": ENGINE_VERSION,
            "feature_schema_version": FEATURE_SCHEMA_VERSION}
