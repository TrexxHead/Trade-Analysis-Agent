"""S3: execution quality. What Kora expected the fill to be, what the simulator assumed, and what your broker gave you.

Read-only. Legs are built only from deals the terminal reports (MT5 `history_deals_get`, via the trades table's raw
deals). A fill is never invented. A leg Kora can't tie to one intent with confidence stays unmatched for review.

Ledger rules:
* `exec_legs` holds one row per broker deal: entry, exit, partial exit, close-by or reversal. It is append-only.
  Ticket, order and position numbers are never stored. Only a keyed hash of each is kept (`ref_hash`, HMAC-SHA256 with
  a salt kept in this PC's database), so legs can be de-duplicated without the account's identifiers.
* Signed adverse error = side x (actual - expected) in price, where side is +1 for a buy and -1 for a sell. Positive
  means you got a worse price than expected; negative means a better one. With no expected price the error is
  unknown, not zero.
* What "expected" means per leg:
  - limit entry: the limit price;
  - market entry: the executable quote when Kora made the decision (ask for a buy, bid for a sell);
  - stop exit: the planned stop;
  - target exit: the planned target;
  - manual close: no expected price.
* Money and R:
  - money = price error / tick size x tick value x volume (tick value is in the account currency);
  - R = money / the planned cash risk of the whole intent;
  - with no tick value, or a deal currency that differs from the account currency with no conversion rate, money and
    R are unknown and the reason is recorded.
* Delay: if the decision time, the delivery time and the quote at delivery are all known, the price drift while the
  alert was on its way or waiting for you (delay cost) is separated from the broker's fill (execution cost).
  Otherwise the single combined implementation shortfall is reported, labelled as combined.
* Totals per intent add each leg's error once (entry legs at their VWAP, exit legs at theirs). The combined shortfall
  is never added on top.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from src.governance import ledger as L

SCHEMA = """
CREATE TABLE IF NOT EXISTS exec_legs (
    leg_id TEXT PRIMARY KEY, ref_hash TEXT NOT NULL UNIQUE, position_hash TEXT, intent_id TEXT, parent_id TEXT,
    trade_id_hash TEXT, leg_kind TEXT NOT NULL, side TEXT NOT NULL, account_kind TEXT, code TEXT, volume REAL,
    deal_time TEXT NOT NULL, actual_price REAL NOT NULL, expected_price REAL, expected_basis TEXT, paper_price REAL,
    benchmark_bid REAL, benchmark_ask REAL, benchmark_at TEXT, decision_at TEXT, delivered_at TEXT, delivery_bid REAL,
    delivery_ask REAL, fees REAL, swap REAL, currency TEXT, account_currency TEXT, conversion REAL, tick_value REAL,
    tick_size REAL, planned_risk_price REAL, planned_risk_cash REAL, entry_volume REAL, assumed_adverse REAL,
    match_method TEXT NOT NULL, match_quality TEXT NOT NULL, match_note TEXT, engine_version TEXT, policy_version TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_exec_legs_intent ON exec_legs(intent_id);
CREATE INDEX IF NOT EXISTS idx_exec_legs_pos ON exec_legs(position_hash);
CREATE TRIGGER IF NOT EXISTS exec_legs_ro BEFORE UPDATE ON exec_legs BEGIN SELECT RAISE(ABORT, 'exec_legs is append-only'); END;
CREATE TRIGGER IF NOT EXISTS exec_legs_nd BEFORE DELETE ON exec_legs BEGIN SELECT RAISE(ABORT, 'exec_legs is append-only'); END;

CREATE TABLE IF NOT EXISTS exec_investigations (
    event_id TEXT PRIMARY KEY, inv_id TEXT NOT NULL, segment TEXT NOT NULL, kind TEXT NOT NULL, metric TEXT,
    observed REAL, assumed REAL, n INTEGER, reason TEXT NOT NULL, actor TEXT NOT NULL, calibration_version TEXT,
    created_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS exec_inv_ro BEFORE UPDATE ON exec_investigations BEGIN SELECT RAISE(ABORT, 'exec_investigations is append-only'); END;
CREATE TRIGGER IF NOT EXISTS exec_inv_nd BEFORE DELETE ON exec_investigations BEGIN SELECT RAISE(ABORT, 'exec_investigations is append-only'); END;

CREATE TABLE IF NOT EXISTS exec_calibrations (
    version TEXT PRIMARY KEY, segment TEXT NOT NULL, assumed_r REAL, basis_json TEXT, supersedes TEXT, actor TEXT NOT NULL,
    reason TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS exec_cal_ro BEFORE UPDATE ON exec_calibrations BEGIN SELECT RAISE(ABORT, 'exec_calibrations is append-only'); END;
CREATE TRIGGER IF NOT EXISTS exec_cal_nd BEFORE DELETE ON exec_calibrations BEGIN SELECT RAISE(ABORT, 'exec_calibrations is append-only'); END;
"""

SALT_KEY = "exec_ref_salt"
MIN_P90_N, MIN_P95_N = 20, 50            # support needed before a tail percentile is shown without a warning
MATERIAL_R, MATERIAL_RATIO = 0.05, 1.25  # a tail is material if it beats the assumption by both margins
INVESTIGATE_N = 20
MATCH_HOURS, MATCH_STOP_FRAC = 12, 0.6   # same window as the trade<->signal link (K03-d)
BUY_SIDES = ("DEAL_TYPE_BUY", "buy", "long", 0)        # how a deal reports its side (read-only history)
SELL_SIDES = ("DEAL_TYPE_SELL", "sell", "short", 1)
REASON = {4: "sl", 5: "tp", "DEAL_REASON_SL": "sl", "DEAL_REASON_TP": "tp", "sl": "sl", "tp": "tp"}


def ensure(conn) -> None:
    L.ensure(conn)
    conn.executescript(SCHEMA)
    conn.commit()


def _now(now=None) -> datetime:
    return now or datetime.now(timezone.utc)


def _t(x):
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return datetime.fromtimestamp(x, timezone.utc)
    d = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ------------------------------------------------------------------ pseudonymised references
def _salt(conn) -> bytes:
    from src.store.db import kv_get, kv_set
    s = kv_get(conn, SALT_KEY)
    if not s:
        s = secrets.token_hex(32)
        kv_set(conn, SALT_KEY, s)
    return bytes.fromhex(s)


def ref(conn, kind: str, value) -> str | None:
    """Keyed hash of a broker identifier. The same ticket always gives the same reference on this PC; the reference
    can't be turned back into the ticket without the local salt."""
    if value in (None, "", 0, "0"):
        return None
    return "r-" + hmac.new(_salt(conn), f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()[:20]


# ------------------------------------------------------------------ pure measurements
def side_sign(side) -> int:
    key = side.strip() if isinstance(side, str) else side
    if key in BUY_SIDES or (isinstance(key, str) and key.lower() in BUY_SIDES):
        return 1
    if key in SELL_SIDES or (isinstance(key, str) and key.lower() in SELL_SIDES):
        return -1
    raise ValueError(f"unknown side {side!r}")


def adverse(side, actual, expected):
    """Signed adverse fill error in price: +ve = worse than expected, -ve = better. None when either is unknown."""
    if actual is None or expected is None:
        return None
    return side_sign(side) * (float(actual) - float(expected))


def to_cash(err_price, volume, tick_size, tick_value, currency=None, account_currency=None, conversion=None):
    """(money in account currency, note). Tick value is quoted in the account currency by the terminal; if the deal is
    in another currency and no conversion is given, the money value is unknown rather than guessed."""
    if err_price is None:
        return None, "no expected price"
    if not tick_size or tick_value is None or volume is None:
        return None, "tick value or size unknown"
    cash = err_price / float(tick_size) * float(tick_value) * float(volume)
    if currency and account_currency and currency != account_currency:
        if not conversion:
            return None, f"{currency}->{account_currency} conversion unknown"
        cash *= float(conversion)
    return cash, None


def to_r(cash, planned_risk_cash):
    if cash is None:
        return None, "money value unknown"
    if not planned_risk_cash:
        return None, "planned cash risk missing"
    return cash / float(planned_risk_cash), None


def vwap(legs: list[dict], key: str = "actual_price"):
    vol = sum(float(x.get("volume") or 0) for x in legs if x.get(key) is not None)
    if vol <= 0:
        return None
    return sum(float(x[key]) * float(x.get("volume") or 0) for x in legs if x.get(key) is not None) / vol


def measure(leg: dict) -> dict:
    """Every derived number for one leg, with the reason when one is unknown."""
    err = adverse(leg["side"], leg.get("actual_price"), leg.get("expected_price"))
    cash, cash_note = to_cash(err, leg.get("volume"), leg.get("tick_size"), leg.get("tick_value"), leg.get("currency"),
                              leg.get("account_currency"), leg.get("conversion"))
    r, r_note = to_r(cash, leg.get("planned_risk_cash"))
    rp = leg.get("planned_risk_price")
    out = {"adverse_price": err, "adverse_cash": cash, "adverse_r": r,
           "adverse_r_unit": (err / float(rp)) if err is not None and rp else None,   # per unit of size: comparable to the sim
           "notes": [n for n in (cash_note, r_note if cash is not None else None) if n]}
    out.update(delay(leg))
    return out


def delay(leg: dict) -> dict:
    """Separate the user's delay from the broker's execution when the data allows it; otherwise say it's combined."""
    s = side_sign(leg["side"])
    act = leg.get("actual_price")
    bench = leg.get("benchmark_ask") if s > 0 else leg.get("benchmark_bid")
    deliv = leg.get("delivery_ask") if s > 0 else leg.get("delivery_bid")
    d_at, v_at, f_at = _t(leg.get("decision_at")), _t(leg.get("delivered_at")), _t(leg.get("deal_time"))
    if leg.get("leg_kind") not in ("entry",) or act is None or bench is None:
        return {"delay_basis": None}
    if deliv is not None and d_at and v_at and f_at:
        return {"delay_basis": "separated", "decision_to_delivery_s": (v_at - d_at).total_seconds(),
                "delivery_to_fill_s": (f_at - v_at).total_seconds(),
                "delay_cost": s * (float(deliv) - float(bench)), "execution_cost": s * (float(act) - float(deliv))}
    return {"delay_basis": "combined", "decision_to_fill_s": (f_at - d_at).total_seconds() if d_at and f_at else None,
            "implementation_shortfall": s * (float(act) - float(bench))}


def intent_totals(legs: list[dict]) -> dict:
    """Per-intent sum: each leg's money error counted once; entries and exits at their own VWAP."""
    ent = [x for x in legs if x["leg_kind"] == "entry"]
    ex = [x for x in legs if x["leg_kind"] in ("exit", "partial_exit", "exit_by")]
    ms = [measure(x) for x in legs]
    known = [m["adverse_cash"] for m in ms if m["adverse_cash"] is not None]
    rs = [m["adverse_r"] for m in ms if m["adverse_r"] is not None]
    return {"entry_vwap": vwap(ent), "exit_vwap": vwap(ex), "entry_volume": sum(float(x.get("volume") or 0) for x in ent),
            "exit_volume": sum(float(x.get("volume") or 0) for x in ex), "adverse_cash": sum(known) if known else None,
            "adverse_r": sum(rs) if rs else None, "legs": len(legs), "legs_unknown": len(legs) - len(known),
            "open_volume": round(sum(float(x.get("volume") or 0) for x in ent) - sum(float(x.get("volume") or 0) for x in ex), 10)}


# ------------------------------------------------------------------ matching
def candidates(conn, code: str, direction: str, at: datetime, price: float, account_kind: str | None) -> tuple[list, list]:
    """Reviewed signals (ELIGIBLE or WATCH) this entry could have followed: (fits, account_mismatches)."""
    rows = [dict(r) for r in conn.execute(
        "SELECT DISTINCT s.* FROM gov_signals s JOIN gov_decisions d ON d.signal_id = s.signal_id "
        "WHERE d.status IN ('ELIGIBLE_FOR_REVIEW', 'WATCH') AND s.code = ? AND s.direction = ?", (code, direction))]
    fits, mism = [], []
    sgn = 1 if direction == "long" else -1
    for s in rows:
        if s.get("entry") is None or s.get("stop") is None:
            continue
        dt = (at - _t(s["first_seen_at"])).total_seconds() / 60
        risk = abs(s["entry"] - s["stop"]) or 1e-12
        if not (0 <= dt <= MATCH_HOURS * 60 and abs(sgn * (price - s["entry"]) / risk) <= MATCH_STOP_FRAC):
            continue
        mode = (s.get("account_mode") or "").lower()
        if account_kind and mode in ("live", "demo") and mode != account_kind:
            mism.append(s)
        else:
            fits.append(s)
    return fits, mism


def match(conn, code, direction, at, price, account_kind, trade_id=None) -> dict:
    """Exact link first (a link you confirmed by hand); then the heuristic, which must be unambiguous: two different
    ideas (parents) that both fit means review, never a guess."""
    if trade_id:
        r = conn.execute("SELECT l.signal_id, l.method FROM gov_trade_links l WHERE l.trade_id = ?", (trade_id,)).fetchone()
        if r is not None and r["method"] in ("manual", "exact"):
            s = L.get_signal(conn, r["signal_id"])
            return {"signal": s, "method": "exact", "quality": "exact", "note": "linked by you"}
    fits, mism = candidates(conn, code, direction, at, price, account_kind)
    parents = {(s.get("parent_id") or s["signal_id"]) for s in fits}
    if len(parents) == 1:
        first = min(fits, key=lambda s: s["first_seen_at"])
        return {"signal": first, "method": "heuristic", "quality": "heuristic",
                "note": f"same market and side within {MATCH_HOURS}h, price within {MATCH_STOP_FRAC} of the stop distance"}
    if len(parents) > 1:
        return {"signal": None, "method": "heuristic", "quality": "review", "note": f"{len(parents)} different setups fit: needs your review"}
    if mism:
        return {"signal": None, "method": "none", "quality": "unmatched",
                "note": f"account mismatch: the nearest setup was for the {mism[0].get('account_mode')} account"}
    return {"signal": None, "method": "none", "quality": "unmatched", "note": "no reviewed setup fits"}


# ------------------------------------------------------------------ building legs from read-only deals
def _deal_side(d):
    return "buy" if side_sign(d.get("type")) > 0 else "sell"


def _plan_for(conn, signal_id):
    if not signal_id:
        return None
    r = conn.execute("SELECT * FROM kora_plans WHERE signal_id = ? ORDER BY id DESC LIMIT 1", (signal_id,)).fetchone()
    return dict(r) if r else None


def _decision_for(conn, signal_id):
    if not signal_id:
        return None
    r = conn.execute("SELECT * FROM gov_decisions WHERE signal_id = ? AND status IN ('ELIGIBLE_FOR_REVIEW', 'WATCH') "
                     "ORDER BY evaluated_at ASC LIMIT 1", (signal_id,)).fetchone()
    return dict(r) if r else None


def assumed_adverse(kind: str, entry_type: str | None, reason: str | None, spread, atr):
    """What the simulator's conservative scenario already allows beyond the expected price, per leg (sim-1.0):
    limit fills and targets at the level (0); a market entry pays 1.5x the spread, so 0.25 spread beyond the quote;
    a stop pays 0.05 ATR slippage (gaps are measured, not assumed)."""
    if kind == "entry":
        if entry_type == "limit":
            return 0.0
        return 0.25 * float(spread) if spread is not None else None
    if reason == "sl":
        return 0.05 * float(atr) if atr is not None else None
    if reason == "tp":
        return 0.0
    return None


def build_legs(conn, trade: dict, code: str, account_kind: str | None, spec: dict | None = None,
               account_currency: str | None = None, delivered: dict | None = None, now=None) -> list[dict]:
    """Turn one trade's raw deals into ledger legs (idempotent: a deal already recorded is skipped).
    spec: {tick_size, tick_value, currency}; delivered: {at, bid, ask} for the alert that reached you, if known."""
    ensure(conn)
    raw = trade.get("raw") or (json.loads(trade["raw_json"]) if trade.get("raw_json") else {})
    deals = sorted(raw.get("deals") or [], key=lambda d: str(d.get("time")))
    if not deals:
        return []
    spec = spec or {}
    opens = [d for d in deals if d.get("entryType") in ("DEAL_ENTRY_IN", "DEAL_ENTRY_INOUT")]
    first = opens[0] if opens else deals[0]
    direction = "long" if _deal_side(first) == "buy" else "short"
    m = match(conn, code, direction, _t(first["time"]), float(first["price"]), account_kind, trade.get("id"))
    sig = m["signal"]
    plan = _plan_for(conn, sig["signal_id"]) if sig else None
    dec = _decision_for(conn, sig["signal_id"]) if sig else None
    ctx = json.loads(sig["context_json"]) if sig and sig.get("context_json") else {}
    spread = (plan or {}).get("spread_at_signal")
    atr = (plan or {}).get("atr_at_signal")
    mid = ctx.get("price")
    bench_bid = bench_ask = None
    if mid is not None and spread is not None:
        bench_bid, bench_ask = float(mid) - spread / 2, float(mid) + spread / 2
    risk_price = abs(sig["entry"] - sig["stop"]) if sig else None
    entry_vol = sum(float(d.get("volume") or 0) for d in opens) or None
    risk_cash = None
    if risk_price and entry_vol and spec.get("tick_size") and spec.get("tick_value") is not None:
        risk_cash = risk_price / float(spec["tick_size"]) * float(spec["tick_value"]) * entry_vol
    pos_hash = ref(conn, "position", first.get("positionId"))
    out, remaining = [], 0.0
    from src.governance.policy import versions
    v = versions()
    for d in deals:
        et = d.get("entryType")
        vol = float(d.get("volume") or 0)
        reason = REASON.get(d.get("reason"))
        if et == "DEAL_ENTRY_IN":
            kind = "entry"
            remaining += vol
        elif et == "DEAL_ENTRY_INOUT":
            kind = "reversal"
        elif et == "DEAL_ENTRY_OUT_BY":
            kind = "exit_by"
            remaining -= vol
        elif et == "DEAL_ENTRY_OUT":
            remaining -= vol
            kind = "partial_exit" if remaining > 1e-9 else "exit"
        else:
            continue
        expected, basis = None, None
        if sig and kind == "entry":
            if (sig.get("entry_type") or "market") == "limit":
                expected, basis = sig["entry"], "limit price"
            else:
                bq = bench_ask if _deal_side(d) == "buy" else bench_bid
                expected, basis = bq, ("quote at decision" if bq is not None else None)
        elif sig and kind in ("exit", "partial_exit", "exit_by"):
            if reason == "sl":
                expected, basis = sig["stop"], "planned stop"
            elif reason == "tp":
                expected, basis = sig["tp1"], "planned target"
            else:
                basis = "manual close: no expected price"
        quality, note = m["quality"], m["note"]
        if kind == "reversal":
            quality, note = "review", "reversal deal: closing and opening volume can't be split reliably"
        leg = {
            "leg_id": uuid.uuid4().hex, "ref_hash": ref(conn, "deal", d.get("id")) or ref(conn, "deal", f"{d.get('time')}|{d.get('price')}|{vol}"),
            "position_hash": pos_hash, "intent_id": sig["signal_id"] if sig else None,
            "parent_id": (sig.get("parent_id") or sig["signal_id"]) if sig else None,
            "trade_id_hash": ref(conn, "trade", trade.get("id")), "leg_kind": kind, "side": _deal_side(d),
            "account_kind": account_kind, "code": code, "volume": vol, "deal_time": _t(d["time"]).isoformat(),
            "actual_price": float(d["price"]), "expected_price": expected, "expected_basis": basis,
            "paper_price": ((plan or {}).get("fill_price") if kind == "entry" else None),
            "benchmark_bid": bench_bid, "benchmark_ask": bench_ask, "benchmark_at": (sig or {}).get("quote_asof"),
            "decision_at": (dec or {}).get("evaluated_at"), "delivered_at": (delivered or {}).get("at"),
            "delivery_bid": (delivered or {}).get("bid"), "delivery_ask": (delivered or {}).get("ask"),
            "fees": float(d.get("commission") or 0) + float(d.get("fee") or 0), "swap": float(d.get("swap") or 0),
            "currency": spec.get("currency"), "account_currency": account_currency, "conversion": spec.get("conversion"),
            "tick_value": spec.get("tick_value"), "tick_size": spec.get("tick_size"), "planned_risk_price": risk_price,
            "planned_risk_cash": risk_cash, "entry_volume": entry_vol,
            "assumed_adverse": assumed_adverse(kind if kind == "entry" else "exit", (sig or {}).get("entry_type"), reason, spread, atr)
            if sig else None,
            "match_method": m["method"], "match_quality": quality, "match_note": note,
            "engine_version": v["engine_version"], "policy_version": v["policy_version"], "created_at": _now(now).isoformat(),
        }
        cols = list(leg)
        cur = conn.execute(f"INSERT OR IGNORE INTO exec_legs ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                           [leg[c] for c in cols])
        if cur.rowcount:
            out.append(leg)
    conn.commit()
    return out


def sync(conn, trades: list[dict], symbol_to_code: dict, kind_of=None, now=None) -> int:
    """Service hook: build legs for every trade whose deals are known (already-recorded deals are skipped)."""
    from src.store.db import kv_get
    ensure(conn)
    specs = kv_get(conn, "symbol_specs", {}) or {}
    acct_ccy = (kv_get(conn, "account", {}) or {}).get("currency")
    n = 0
    for t in trades:
        if not (t.get("raw_json") or t.get("raw")):
            continue
        code = symbol_to_code.get(t.get("symbol")) or t.get("symbol")
        n += len(build_legs(conn, t, code, (kind_of(t.get("account_id")) or None) if kind_of else None, specs.get(code),
                            acct_ccy, None, now))
    return n


def legs(conn, since: str | None = None) -> list[dict]:
    ensure(conn)
    q, p = "SELECT * FROM exec_legs", []
    if since:
        q, p = q + " WHERE deal_time >= ?", [since]
    return [dict(r) for r in conn.execute(q + " ORDER BY deal_time", p)]


# ------------------------------------------------------------------ report, investigations, calibration
def _pct(xs, f):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * f
    lo, hi = int(k), min(len(xs) - 1, int(k) + 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def segment_of(leg: dict) -> str:
    h = _t(leg["deal_time"]).hour
    sess = "asia" if h < 7 else "london" if h < 12 else "new_york" if h < 21 else "late"
    kind = "entry" if leg["leg_kind"] == "entry" else "exit"
    return f"{leg.get('code')}|{kind}|{leg.get('account_kind') or 'unknown'}|{sess}"


def current_calibration(conn, segment: str) -> dict | None:
    r = conn.execute("SELECT * FROM exec_calibrations WHERE segment = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                     (segment,)).fetchone()
    return dict(r) if r else None


def report(conn, days: int = 90, now=None) -> dict:
    """By segment (market, entry/exit, account, session): counts, matched share, missing references, median/p90/p95
    adverse error in R per unit of size, with support warnings, the simulator's assumption next to what was observed,
    and any recalibration shown beside the original."""
    ensure(conn)
    since = (_now(now) - timedelta(days=days)).isoformat()
    rows = legs(conn, since)
    segs: dict = {}
    for leg in rows:
        segs.setdefault(segment_of(leg), []).append(leg)
    out = []
    for seg, ls in sorted(segs.items()):
        ms = [(x, measure(x)) for x in ls]
        matched = [x for x in ls if x["match_quality"] in ("exact", "heuristic")]
        rs = [m["adverse_r_unit"] for x, m in ms if m["adverse_r_unit"] is not None]
        assumed = [x["assumed_adverse"] / x["planned_risk_price"] for x in ls
                   if x.get("assumed_adverse") is not None and x.get("planned_risk_price")]
        warn = []
        if len(rs) < MIN_P90_N:
            warn.append(f"only {len(rs)} measured legs: p90 needs {MIN_P90_N}")
        if len(rs) < MIN_P95_N:
            warn.append(f"p95 needs {MIN_P95_N}")
        cal = current_calibration(conn, seg)
        out.append({
            "segment": seg, "legs": len(ls), "matched": len(matched),
            "matched_share": len(matched) / len(ls) if ls else None,
            "review": sum(1 for x in ls if x["match_quality"] == "review"),
            "unmatched": sum(1 for x in ls if x["match_quality"] == "unmatched"),
            "missing_expected": sum(1 for x in ls if x.get("expected_price") is None),
            "missing_risk": sum(1 for x in ls if x.get("intent_id") and not x.get("planned_risk_cash")),
            "measured": len(rs), "median_r": _pct(rs, 0.5),
            "p90_r": _pct(rs, 0.9) if len(rs) >= MIN_P90_N else None,
            "p95_r": _pct(rs, 0.95) if len(rs) >= MIN_P95_N else None,
            "p90_r_low_support": _pct(rs, 0.9) if 0 < len(rs) < MIN_P90_N else None,
            "assumed_r": (sum(assumed) / len(assumed)) if assumed else None,
            "recalibrated_r": cal["assumed_r"] if cal else None, "calibration_version": cal["version"] if cal else None,
            "warnings": warn,
        })
    tot = len(rows)
    return {"since": since, "days": days, "legs": tot, "segments": out,
            "matched_share": (sum(1 for x in rows if x["match_quality"] in ("exact", "heuristic")) / tot) if tot else None,
            "source": "your read-only MT5 deal history", "fixture": False,
            "empty_reason": None if tot else "No broker deals recorded yet. Legs appear after the MT5 history sync runs on your PC."}


def _open_investigations(conn) -> dict:
    st: dict = {}
    for r in conn.execute("SELECT * FROM exec_investigations ORDER BY created_at, rowid"):
        r = dict(r)
        if r["kind"] == "open":
            st[r["inv_id"]] = r
        elif r["kind"] == "close":
            st.pop(r["inv_id"], None)
    return st


def investigate(conn, rep: dict | None = None, now=None) -> list[str]:
    """Open an investigation for every segment whose tail beats the assumption materially (n >= 20, p90 exceeds the
    assumed allowance by >= 0.05R and by >= 25%). One open investigation per segment and calibration version."""
    ensure(conn)
    rep = rep or report(conn, now=now)
    openi = {(r["segment"], r.get("calibration_version")) for r in _open_investigations(conn).values()}
    opened = []
    for s in rep["segments"]:
        base = s["recalibrated_r"] if s["recalibrated_r"] is not None else s["assumed_r"]
        if s["measured"] < INVESTIGATE_N or s["p90_r"] is None or base is None:
            continue
        if s["p90_r"] - base >= MATERIAL_R and s["p90_r"] >= base * MATERIAL_RATIO:
            key = (s["segment"], s.get("calibration_version"))
            if key in openi:
                continue
            inv = "INV-" + uuid.uuid4().hex[:8]
            conn.execute("INSERT INTO exec_investigations (event_id, inv_id, segment, kind, metric, observed, assumed, n, reason, "
                         "actor, calibration_version, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (uuid.uuid4().hex, inv, s["segment"], "open", "p90_adverse_r", s["p90_r"], base, s["measured"],
                          f"p90 adverse {s['p90_r']:+.3f}R vs assumed {base:+.3f}R", "kora", s.get("calibration_version"),
                          _now(now).isoformat()))
            opened.append(inv)
    conn.commit()
    return opened


def close_investigation(conn, inv_id: str, actor: str, reason: str, now=None) -> None:
    ensure(conn)
    if actor not in ("user", "kora") or len((reason or "").strip()) < 10:
        raise ValueError("actor must be user or kora, with a reason of at least 10 characters")
    r = _open_investigations(conn).get(inv_id)
    if r is None:
        raise KeyError(inv_id)
    conn.execute("INSERT INTO exec_investigations (event_id, inv_id, segment, kind, reason, actor, calibration_version, created_at) "
                 "VALUES (?,?,?,?,?,?,?,?)", (uuid.uuid4().hex, inv_id, r["segment"], "close", reason.strip(), actor,
                                              r.get("calibration_version"), _now(now).isoformat()))
    conn.commit()


def investigations(conn, open_only: bool = False) -> list[dict]:
    ensure(conn)
    if open_only:
        return list(_open_investigations(conn).values())
    return [dict(r) for r in conn.execute("SELECT * FROM exec_investigations ORDER BY created_at DESC, rowid DESC")]


def recalibrate(conn, segment: str, assumed_r: float, actor: str, reason: str, basis: dict | None = None, now=None) -> str:
    """A new, versioned cost assumption for one segment. The original stays in the ledger and in the report beside it.
    Kora may only make an assumption MORE conservative; lowering one needs you."""
    ensure(conn)
    if actor not in ("user", "kora") or len((reason or "").strip()) < 10:
        raise ValueError("actor must be user or kora, with a reason of at least 10 characters")
    prev = current_calibration(conn, segment)
    if actor == "kora" and prev and assumed_r < (prev["assumed_r"] or 0):
        raise PermissionError("Kora can't lower a cost assumption; only you can")
    ver = f"cal-{segment.split('|')[0]}-{uuid.uuid4().hex[:6]}"
    conn.execute("INSERT INTO exec_calibrations (version, segment, assumed_r, basis_json, supersedes, actor, reason, created_at) "
                 "VALUES (?,?,?,?,?,?,?,?)", (ver, segment, float(assumed_r), json.dumps(basis or {}, default=str),
                                              prev["version"] if prev else None, actor, reason.strip(), _now(now).isoformat()))
    conn.commit()
    return ver


def calibrations(conn, segment: str | None = None) -> list[dict]:
    ensure(conn)
    q, p = "SELECT * FROM exec_calibrations", []
    if segment:
        q, p = q + " WHERE segment = ?", [segment]
    return [dict(r) for r in conn.execute(q + " ORDER BY created_at, rowid", p)]
