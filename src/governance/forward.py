"""Forward (paper) outcomes on the shared simulator (K02 first consumer).

New Kora plans and strategy signals are tagged at creation with the spread and ATR observed then and
the time the signal became known; they are resolved by src.sim.engine under three cost scenarios.
The stored result_r/r is the CONSERVATIVE net R (what legacy screens show); observed and severe are
kept beside it. Plans logged before this change keep the legacy resolver and stay engine_version NULL,
which evidence.report() counts as incompatible.
"""
from __future__ import annotations

import json

from src.governance import ledger as L
from src.sim.engine import ENGINE_VERSION, Intent, scenarios

LEGACY_STATUS = {"won": "won", "lost": "lost", "timeout": "expired", "unfilled": "not_filled"}


def tag_plan(conn, plan_id: int, signal_id: str | None, spread: float | None, atr: float | None, known_at: str) -> None:
    L.ensure(conn)
    conn.execute("UPDATE kora_plans SET signal_id = ?, engine_version = ?, spread_at_signal = ?, atr_at_signal = ?, known_at = ? "
                 "WHERE id = ?", (signal_id, ENGINE_VERSION, spread, atr, known_at, plan_id))
    conn.commit()


def intent_for(p: dict, fill_bars: int = 6, max_hold: int = 48) -> Intent:
    return Intent(p["direction"], p.get("entry_type") or "market", float(p["entry"]), float(p["stop"]), float(p["tp1"]),
                  p.get("known_at") or p["created_at"], fill_bars=fill_bars, max_hold=max_hold)


def resolve(bars: list[dict], p: dict) -> dict | None:
    """Engine outcome for one tagged plan/signal, or None while it's still pending/open."""
    res = scenarios(bars, intent_for(p), p.get("spread_at_signal"), p.get("atr_at_signal"))
    cons = res["conservative"]
    if cons.status == "invalid":
        return {"status": "invalid", "legacy_status": "not_filled", "net_r": None, "outcome": cons.as_dict()}
    if not cons.final:
        return None
    alt_r = None
    if cons.ambiguous:            # S3.02: the target-first alternative bound, kept beside the conservative result
        from src.sim.engine import costs_for, simulate
        alt = simulate(bars, intent_for(p), costs_for("conservative", p.get("spread_at_signal"), p.get("atr_at_signal")),
                       tie="target")
        alt_r = alt.net_r if alt.final else None
    return {"net_r_alt": alt_r if cons.ambiguous else cons.net_r, "status": cons.status, "legacy_status": LEGACY_STATUS[cons.status], "net_r": cons.net_r,
            "gross_r": cons.gross_r, "cost_r": cons.cost_r, "net_r_observed": res["observed"].net_r,
            "net_r_severe": res["severe"].net_r, "mfe_r": cons.mfe_r, "mae_r": cons.mae_r, "ambiguous": cons.ambiguous,
            "cost_known": cons.cost_known, "fill_time": cons.fill_time, "fill_price": cons.fill_price,
            "exit_time": cons.exit_time, "exit_reason": cons.exit_reason,
            "outcome": {**cons.as_dict(), "net_r_alt": alt_r if cons.ambiguous else cons.net_r}}


def store_plan_outcome(conn, plan_id: int, o: dict) -> None:
    L.ensure(conn)
    conn.execute(
        "UPDATE kora_plans SET status = ?, result_r = ?, resolved_at = ?, net_r = ?, gross_r = ?, cost_r = ?, net_r_observed = ?, "
        "net_r_severe = ?, mfe_r = ?, mae_r = ?, ambiguous = ?, cost_known = ?, fill_time = ?, fill_price = ?, exit_time = ?, "
        "exit_reason = ?, outcome_json = ? WHERE id = ?",
        (o["legacy_status"], o.get("net_r"), L.now_iso(), o.get("net_r"), o.get("gross_r"), o.get("cost_r"), o.get("net_r_observed"),
         o.get("net_r_severe"), o.get("mfe_r"), o.get("mae_r"), int(bool(o.get("ambiguous"))), int(bool(o.get("cost_known"))),
         o.get("fill_time"), o.get("fill_price"), o.get("exit_time"), o.get("exit_reason"), json.dumps(o.get("outcome")), plan_id))
    conn.commit()


def apply_to_signal(s: dict, o: dict) -> dict:
    """Same outcome fields on a strategy-watch signal (kept in kv)."""
    s.update({"status": o["legacy_status"] if o["legacy_status"] != "expired" else "expired", "r": o.get("net_r"),
              "engine_status": o["status"]})
    for k in ("net_r", "gross_r", "cost_r", "net_r_observed", "net_r_severe", "mfe_r", "mae_r", "ambiguous", "cost_known",
              "fill_time", "exit_time", "exit_reason"):
        s[k] = o.get(k)
    s["resolved_at"] = L.now_iso()
    return s
