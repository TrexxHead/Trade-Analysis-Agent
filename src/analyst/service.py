"""The Kora service: one long-running async process that
  - keeps live quotes / positions / account state flowing into SQLite (every ~2s),
  - re-analyses the whole watchlist every `interval_minutes`,
  - logs explainable decisions, refreshes the economic calendar and the
    cross-instrument correlation matrix, snapshots candles for closed trades
    (the journal's chart thumbnails), and pushes alerts.

Kora never places, modifies or closes an order. Control state (RUNNING /
PAUSED / STOPPED) is set from the hub's Kora page and read here each loop:
  RUNNING - analyse + alert;  PAUSED - analyse, alerts muted;  STOPPED - feed only.
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import sys
import traceback
import uuid
from datetime import datetime, timedelta, timezone

from src.analyst import llm, notify
from src.analyst.config import get_settings, instruments, load_watchlist
from src.analyst.engine import analyse_instrument, decision_for
from src.analyst.fundamentals import fetch_calendar, instrument_fundamentals
from src.analyst import ta
from src.store.db import (
    add_decision, get_quotes, get_setup_stats, get_trade_charts, get_trades, kora_connection, kv_get, kv_set,
    latest_analyses, list_decisions, open_plans, prune_analyses, record_plan, resolve_plan_row, save_analysis,
    similar_plan_exists,
    save_trade_chart, upsert_quotes,
)
from src.analyst.calibration import resolve_plan
from src.live.sources import make_source

FEED_SECONDS = 2.0
CALENDAR_REFRESH = timedelta(hours=1)


def now() -> datetime:
    return datetime.now(timezone.utc)


ACT_SEV = {"HOLD": 0, "PROTECT": 1, "TIGHTEN": 2, "TAKE_PARTIAL": 2, "CLOSE": 3}


def by_code_safe() -> dict:
    try:
        from src.analyst.config import by_code
        return by_code()
    except Exception:
        return {}


class KoraService:
    def __init__(self):
        self.conn = kora_connection()
        self.wl = load_watchlist()
        self.all_instruments = instruments()
        self.source = make_source(self.all_instruments)
        self._last_feed = 0.0
        try:
            self.source.set_live(self.live_codes())
        except Exception:
            traceback.print_exc()
        self._mt5_down_since = None
        self.started_at = now()
        self.last_cycle: datetime | None = None
        self.last_calendar: datetime | None = None
        self.calendar: list[dict] = kv_get(self.conn, "calendar", []) or []
        self.day_open: dict[str, float] = {}
        self._db_busy_since: datetime | None = None
        self._db_busy_said: datetime | None = None

    # ------------------------------------------------------------------ live set
    CHART_VIEW_MIN = 15

    def live_codes(self) -> set[str]:
        """Markets that need a live price: the ones Kora scans, your open positions (live and demo), open paper
        trades, your active line alerts, and any chart opened in the hub in the last 15 minutes. Every other market
        stays fully available (charts, history, research) without streaming prices nobody is looking at."""
        from src.analyst.config import scan_codes
        codes = set(scan_codes(get_settings(self.conn)))
        try:
            from src.store import accounts as ACC
            codes |= {p.get("code") for p in ACC.all_positions(self.conn) if p.get("code")}
        except Exception:
            pass
        try:
            codes |= {r[0] for r in self.conn.execute("SELECT DISTINCT code FROM paper_trades WHERE status IN ('pending', 'open')")}
        except Exception:
            pass
        try:
            from src.analyst import line_alerts as LA
            codes |= {a["code"] for a in LA.listing(self.conn) if a.get("status") == "active"}
        except Exception:
            pass
        cut = now() - timedelta(minutes=self.CHART_VIEW_MIN)
        for code, at in (kv_get(self.conn, "chart_views", {}) or {}).items():
            try:
                if datetime.fromisoformat(at) >= cut:
                    codes.add(code)
            except (TypeError, ValueError):
                pass
        known = {m["code"] for m in self.all_instruments}
        return {c for c in codes if c in known}

    async def refresh_live(self) -> None:
        try:
            self.source.set_live(self.live_codes())
            if hasattr(self.source, "apply_live"):
                await self.source.apply_live()
        except Exception:
            traceback.print_exc()

    async def breathe(self) -> None:
        """Called between markets during a scan: keeps prices flowing (and the Deriv socket read) while a long scan
        runs, instead of freezing the hub until the scan ends."""
        import time as _t
        if _t.monotonic() - self._last_feed >= FEED_SECONDS:
            try:
                self.write_feed()
            except Exception:
                pass
        await asyncio.sleep(0)

    # ------------------------------------------------------------------ database busy
    def _db_busy(self, e: Exception) -> bool:
        """Another writer held the database past the 15 s wait. Say so in one line a minute (not a traceback every
        tick) and carry on: the loop retries, and the Telegram thread keeps answering. False = not a lock error."""
        msg = str(e).lower()
        if "locked" not in msg and "busy" not in msg:
            return False
        t = now()
        if self._db_busy_since is None:
            self._db_busy_since = t
        if self._db_busy_said is None or (t - self._db_busy_said).total_seconds() >= 60:
            self._db_busy_said = t
            mins = (t - self._db_busy_since).total_seconds() / 60
            print(f"{t:%H:%M:%S} database busy for {mins:.0f} min: another program is writing to data/trades.db "
                  "(a second Kora window, a script, or a long job). Retrying; close any extra Kora windows.",
                  file=sys.stderr)
        return True

    def _db_ok(self) -> None:
        if self._db_busy_since is not None:
            mins = (now() - self._db_busy_since).total_seconds() / 60
            print(f"{now():%H:%M:%S} database free again after {mins:.1f} min.", file=sys.stderr)
            self._db_busy_since = self._db_busy_said = None

    # ------------------------------------------------------------------ feed
    def write_feed(self):
        import time as _t
        self._last_feed = _t.monotonic()
        try:
            snap = self.source.snapshot()
        except Exception as e:
            # keep the heartbeat alive so the hub shows *why* data stopped, and retry next tick
            kv_set(self.conn, "feed_error", {"at": now().isoformat(), "error": str(e)})
            if self.source.name == "mt5" and self._mt5_down_since is None:
                self._mt5_down_since = now()
            hb = kv_get(self.conn, "heartbeat") or {}
            kv_set(self.conn, "heartbeat", {**hb, "ts": now().isoformat(), "source": self.source.name,
                                            "feed_ok": False, "feed_error": str(e)})
            return
        self._mt5_down_since = None
        if kv_get(self.conn, "feed_error"):
            self.conn.execute("DELETE FROM kv WHERE key = 'feed_error'")
            self.conn.commit()
        if snap.get("specs"):
            kv_set(self.conn, "symbol_specs", snap["specs"])
        # cloud mode: the account comes from the PC sync agent - a feed without an account (Deriv) must not wipe it
        synced = not snap.get("account") and kv_get(self.conn, "account_sync")
        q = snap["quotes"]
        for code, quote in q.items():
            if code in self.day_open and not quote.get("day_open"):
                quote["day_open"] = self.day_open[code]
        upsert_quotes(self.conn, q)
        try:
            from src.analyst import spreads
            spreads.record(self.conn, q)       # throttled: one sample per market per 5 minutes
            from src.governance import registry as RG
            RG.record_spreads(self.conn, q, self.source.name)    # K06-e: raw observations in the ledger, every 15 min
        except Exception as e:
            print(f"spread log failed: {e}", file=sys.stderr)
        self.paper_tick(q)
        if synced or not snap.get("account"):
            if synced:
                self.track_equity(kv_get(self.conn, "account") or {})
            elif not kv_get(self.conn, "account"):
                kv_set(self.conn, "positions", snap["positions"])
        else:
            # live account -> primary; a demo (when a live one exists) is kept alongside with a DEMO badge
            from src.store import accounts
            a = snap["account"]
            kv_set(self.conn, "terminal_account", {"login": a.get("login"), "type": a.get("type"), "at": now().isoformat()})
            if accounts.apply_snapshot(self.conn, a, snap["positions"], snap.get("orders", []), via="terminal") == "primary":
                self.track_equity(snap["account"])
        state = self.control()
        kv_set(self.conn, "heartbeat", {
            "ts": now().isoformat(), "source": self.source.name, "latency_ms": self.source.latency_ms,
            "started_at": self.started_at.isoformat(), "state": state["state"],
            "last_cycle": self.last_cycle.isoformat() if self.last_cycle else None,
            "next_cycle": self.next_cycle_at().isoformat() if state["state"] != "STOPPED" else None,
            "errors": self.source.errors, "pid": os.getpid(), "feed_ok": True,
            "broker_connected": (snap.get("health") or {}).get("broker", True),
        })

    def paper_tick(self, quotes: dict):
        from src.analyst import paper
        try:
            for t in paper.process(self.conn, quotes):
                if t["policy"] != "tp1":
                    continue
                row = self.conn.execute("SELECT status, r, pnl FROM paper_trades WHERE id = ?", (t["id"],)).fetchone()
                add_decision(self.conn, f"PAPER — {t['code']} {t['direction']} {t['setup_name']} {row['status']} ({row['r']:+.2f}R)",
                             "g" if row["status"] == "won" else "r" if row["status"] == "lost" else "b",
                             f"Kora's paper account closed this trade at {row['pnl']:+.2f} USD. Same plan is also being "
                             f"tested with breakeven-to-TP2 and quick-1R management - see the Lab.", code=t["code"])
        except Exception as e:
            print(f"paper tick failed: {e}", file=sys.stderr)

    def paper_rules(self, candles: dict, active: list[dict]):
        from src.analyst import paper
        from src.analyst.research import spread_for
        try:
            quotes = get_quotes(self.conn)
            for t in paper.manage_rules(self.conn, candles, {m["code"]: m for m in active}, lambda c: spread_for(c, quotes)):
                row = self.conn.execute("SELECT status, r, pnl, note FROM paper_trades WHERE id = ?", (t["id"],)).fetchone()
                add_decision(self.conn, f"PAPER — {t['code']} {t['direction']} {t['setup_name']} {row['status']} ({row['r']:+.2f}R, own exit)",
                             "g" if row["status"] == "won" else "r" if row["status"] == "lost" else "b",
                             f"Forward test of the strategy's own exit rule: {row['note']}. Paper P/L {row['pnl']:+.2f} USD.", code=t["code"])
        except Exception as e:
            print(f"paper rule management failed: {e}", file=sys.stderr)

    def _feedback_bg(self):
        """Send queued feedback to Notion / Sheets - only if you switched a destination on and configured it.
        Runs in a worker thread with its own connection, never on the scan loop."""
        conn = None
        try:
            from src.feedback import adapters, outbox
            conn = kora_connection()
            ad = adapters.from_settings(conn)
            if ad:
                outbox.run_once(conn, ad)
        except Exception:
            traceback.print_exc()
        finally:
            if conn is not None:
                conn.close()
            self._syncing_fb = False

    def _backup_bg(self):
        """Consistent snapshots off the scan loop: trades.db hourly, candles.db daily, a restore check
        of the newest snapshot once a day, then retention. Never blocks prices, alerts or scans."""
        conn = None
        try:
            from src.ops import backup as BK
            conn = kora_connection()          # this runs in a worker thread: never share the loop's connection
            cfg = get_settings(conn).get("backup") or {}
            if not cfg.get("enabled", True):
                return
            st, state = BK.status(), kv_get(conn, "backup_state", {}) or {}
            t = now()

            def older(key, hours):
                at = state.get(key)
                return not at or (t - datetime.fromisoformat(at)).total_seconds() >= float(hours) * 3600 - 60

            dbs = {}
            if older("trades_at", cfg.get("every_hours", 1)):
                dbs["trades"] = BK.DATA / "trades.db"
            if older("candles_at", cfg.get("candles_every_hours", 24)):
                dbs["candles"] = BK.DATA / "candles.db"
            if dbs:
                snap = BK.snapshot(dbs, label="daily" if "candles" in dbs else "hourly", offsite=cfg.get("offsite_dir"))
                for k in dbs:
                    state[f"{k}_at"] = t.isoformat()
                state["last"] = snap.name
                if older("verified_at", 24):
                    res = BK.verify(snap)
                    state["verified_at"], state["verified_ok"] = t.isoformat(), res.get("ok")
                    if not res.get("ok"):
                        add_decision(conn, "BACKUP — restore check FAILED", "r", f"{snap.name}: {res}")
                BK.prune()
                if state.get("error"):
                    from src.governance import registry as RG
                    RG.resolve_incident(conn, "backup", "snapshot", f"backup {snap.name} succeeded")
                state.pop("error", None)
                state.pop("error_at", None)
                kv_set(conn, "backup_state", state)
            elif st.get("count") == 0:
                kv_set(conn, "backup_state", {})
        except Exception as e:
            # Record it where health, the hub and /status can see it; log to the decision feed once per new error.
            msg = str(e)[:400] or type(e).__name__
            print(f"backup failed: {msg}", file=sys.stderr)
            try:
                if conn is not None:
                    state = kv_get(conn, "backup_state", {}) or {}
                    if state.get("error") != msg:
                        add_decision(conn, "BACKUP — failed", "r", msg)
                    from src.governance import registry as RG
                    RG.open_incident(conn, "backup", "snapshot", msg, severity="error")
                    state.update(error=msg, error_at=now().isoformat())
                    kv_set(conn, "backup_state", state)
            except Exception:
                traceback.print_exc()
        finally:
            if conn is not None:
                conn.close()
            self._backing_up = False

    def _refine_bg(self):
        try:
            self.refine()
        finally:
            self._refining = False

    def refine(self):
        """Self-refinement: weekly retrain, auto-tune losing setups, best management style."""
        from src.analyst import refine
        conn = kora_connection()  # runs in a worker thread: SQLite connections can't cross threads
        try:
            if refine.retrain_due(conn):
                refine.retrain(conn, self.history_for_training)
            if refine.research_due(conn):
                from src.analyst.strategies import history
                refine.run_research(conn, lambda m, tf, n: history(m, tf, n, self.source.name), self.source.name)
            refine.auto_tune(conn)
            refine.best_policy(conn)
        except Exception as e:
            print(f"refine failed: {e}", file=sys.stderr)
        try:
            self.autopilot(conn)
        except Exception as e:
            traceback.print_exc()
            print(f"autopilot failed: {e}", file=sys.stderr)

    def autopilot(self, conn):
        """Kora's own research: invent, test, forward-test, promote and retire strategies (never trades)."""
        from src.analyst import autopilot as AP
        from src.analyst.research import spread_for
        from src.analyst.strategies import history
        settings = get_settings(conn)
        if not AP.due(conn, settings):
            return
        src = self.source.name if self.source.name in ("mt5", "deriv") else "deriv"
        quotes = get_quotes(conn)
        ap = settings.get("autopilot") or {}
        print("Autopilot: researching new strategies...")
        res = AP.run(conn, lambda m, tf, n: history(m, tf, n, src), lambda c: spread_for(c, quotes), settings,
                     float(ap.get("budget_minutes", 12)))
        print(f"Autopilot: {res['tried']} ideas tested, {len(res['born'])} born, {len(res['retired'])} retired "
              f"in {res['minutes']} min.")

    def history_for_training(self, meta: dict, days: int) -> list[dict]:
        from src.live.sources import fetch_candles_sync
        if self.source.name == "mt5":
            from src.ingest.mt5_local import candle_history
            return candle_history(meta["symbol"], "H1", days)
        if self.source.name == "sim":
            from src.live.sim import gen_candles
            return gen_candles(meta["code"], "H1", days * 24)
        if self.source.name == "metaapi":
            from src.ingest.metatrader import fetch_candle_history
            return fetch_candle_history(meta["symbol"], "H1", days)
        return fetch_candles_sync(meta, "H1", min(days * 24, 5000), "deriv")

    def track_equity(self, account: dict):
        eq = account.get("equity")
        if eq is None:
            return
        peak = kv_get(self.conn, "equity_peak")
        if peak is None or eq > peak:
            kv_set(self.conn, "equity_peak", eq)
        hist = kv_get(self.conn, "equity_history", []) or []
        if not hist or now() - datetime.fromisoformat(hist[-1][0]) >= timedelta(minutes=5):
            hist.append([now().isoformat(), round(eq, 2)])
            kv_set(self.conn, "equity_history", hist[-600:])
        # start-of-day equity (UTC) for the daily P/L figure
        sod = kv_get(self.conn, "equity_sod") or {}
        today = now().date().isoformat()
        if sod.get("date") != today:
            kv_set(self.conn, "equity_sod", {"date": today, "equity": eq})

    def control(self) -> dict:
        return kv_get(self.conn, "agent_control", None) or {"state": "RUNNING", "run_now": False}

    def next_cycle_at(self) -> datetime:
        mins = get_settings(self.conn)["interval_minutes"]
        return (self.last_cycle or self.started_at - timedelta(days=1)) + timedelta(minutes=mins)

    # -------------------------------------------------------------- analysis
    async def fetch_all(self, active: list[dict]) -> dict[str, dict[str, list[dict]]]:
        sem = asyncio.Semaphore(4)
        out: dict[str, dict[str, list[dict]]] = {m["code"]: {} for m in active}

        from src.ingest import history as HIST
        src_name = self.source.name if self.source.name in ("mt5", "deriv") else None
        moved = self.__dict__.setdefault("_bars_moved", {"downloaded": 0, "requests": 0})

        async def one(m, tf, n):
            async with sem:
                try:      # stored bars first, then only the new ones from the feed (src/ingest/history.py)
                    bars, info = await HIST.get(src_name, m["code"], tf, n,
                                                lambda k: self.source.candles(m["symbol"], tf, k))
                    out[m["code"]][tf] = bars
                    moved["downloaded"] += info["downloaded"]
                    moved["requests"] += 1
                except Exception as e:
                    self.source.errors[m["code"]] = f"{tf} candles failed: {e}"

        from src.analyst import strategies as ST
        from src.analyst import strategy_watch as SW
        settings = get_settings(self.conn)
        from src.analyst import autopilot as AP
        need = SW.needed_timeframes(settings, [m["code"] for m in active], AP.strategies(self.conn))
        jobs = []
        for m in active:
            tfs = dict(self.wl["timeframes"])
            st = ST.active_for(settings, m["code"])
            if st and ST.mode_for(settings, m["code"]) != "kora":
                tf = st["params"]["entry_tf"]
                tfs[tf] = max(tfs.get(tf, 0), ST.bars_needed(st))
            from src.analyst import research as RSH
            for r in RSH.promoted(kv_get(self.conn, "research"), m["code"]):
                tfs[r["tf"]] = max(tfs.get(r["tf"], 0), 600)
            for tf, n in (need.get(m["code"]) or {}).items():      # every one of your strategies, not just the active one
                tfs[tf] = max(tfs.get(tf, 0), n)
            jobs += [one(m, tf, n) for tf, n in tfs.items()]
        await asyncio.gather(*jobs)
        return out          # every download was already saved to the candle store by HIST.get

    async def agent_reviews(self, rep: dict, meta: dict, bars: dict, settings: dict) -> None:
        """Atlas's independent review of this market's setup, if it qualifies (src/agents/orchestrator.py). Runs in a
        worker thread with its own connection. Shadow mode changes nothing; veto mode can only downgrade to Watch."""
        from src.agents import orchestrator as OR
        try:
            if not OR.ready(settings):
                return
            picks = OR.pick(self.conn, settings, rep, list(self.wl_codes(settings)), now())
            if not picks:
                return
            env = self.gov_env

            def work():
                c = kora_connection()
                try:
                    for cand in picks:
                        OR.review_candidate(c, settings, env, rep, meta, cand, bars)
                finally:
                    c.close()
            await asyncio.to_thread(work)
            from src.governance import gate as GATE
            GATE.refresh_head(rep)        # a veto (veto mode only) can change the market's headline decision
        except Exception:
            traceback.print_exc()

    def wl_codes(self, settings: dict):
        from src.analyst.config import watchlist_codes
        return watchlist_codes(settings)

    def _releases_bg(self):
        """X1: actual US release figures from BLS, fetched only after a scheduled release (cheap check otherwise)."""
        conn = None
        try:
            from src.ingest import releases as RL
            conn = kora_connection()
            r = RL.poll(conn, kv_get(conn, "calendar", []) or [])
            if r.get("new"):
                print(f"Releases: {r['new']} new figure(s) from BLS")
        except Exception:
            traceback.print_exc()
        finally:
            if conn is not None:
                conn.close()
            self._releases_running = False

    def _agents_bg(self):
        """Atlas's scheduled jobs (daily review, weekly council, critiques of new lab births), off the scan loop."""
        conn = None
        try:
            from src.agents import orchestrator as OR
            conn = kora_connection()
            settings = get_settings(conn)
            ran = OR.run_scheduled(conn, settings)
            n = OR.critique_new_births(conn, settings)
            if ran or n:
                print(f"Atlas: {', '.join(ran + ([f'{n} lab critique(s)'] if n else []))}")
        except Exception:
            traceback.print_exc()
        finally:
            if conn is not None:
                conn.close()
            self._agents_running = False

    def refresh_trading_hours(self, active: list[dict], every_h: float = 24) -> None:
        """Re-learn each market's trading hours from the candle store once a day, so a closed market reads
        "Market closed" rather than "Data unavailable" (src/ingest/sessions.py)."""
        from src.ingest import sessions as SS
        try:
            have = kv_get(self.conn, SS.KEY, {}) or {}
            stamps = [h.get("learned_at") for h in have.values() if h.get("learned_at")]
            fresh = stamps and (now() - datetime.fromisoformat(min(stamps))).total_seconds() < every_h * 3600
            if fresh and all(m["code"] in have for m in active):
                return
            name = getattr(self.source, "name", "")
            srcs = [name] + [x for x in ("mt5", "deriv") if x != name]
            SS.refresh(self.conn, [m["code"] for m in active], [x for x in srcs if x in ("mt5", "deriv")])
        except Exception:
            traceback.print_exc()

    def reconcile_gap(self, settings: dict) -> bool:
        """K04-b: if scans stopped for a while (PC asleep, service stopped, crash), record the gap as an incident.
        Nothing queued before the gap is sent: every alert is rebuilt from this scan's fresh decisions."""
        last = (kv_get(self.conn, "last_cycle") or {}).get("at")
        if not last:
            return False
        try:
            gap = (now() - datetime.fromisoformat(last)).total_seconds()
        except ValueError:
            return False
        every = float(settings.get("interval_minutes", 15)) * 60
        if gap <= 3 * every:
            return False
        from src.governance import registry as RG
        RG.record_gap(self.conn, "scan_gap", "service", (datetime.fromisoformat(last) + timedelta(seconds=every)).isoformat(),
                      now().isoformat(), f"No scans for {gap / 60:.0f} min (PC asleep, Kora stopped or crashed). "
                      "Nothing from before the gap was sent; alerts restart from this scan.")
        self._pending_alerts = []
        add_decision(self.conn, f"GAP — no scans for {gap / 60:.0f} min", "a",
                     "Recorded as an incident. Signals are re-checked from scratch; nothing stale will be alerted.")
        return True

    async def cycle(self, state: str):
        settings = get_settings(self.conn)
        active = instruments(include_disabled=False, settings=settings)
        cycle_id = uuid.uuid4().hex[:10]
        t0 = now()
        try:
            self.reconcile_gap(settings)
        except Exception:
            traceback.print_exc()
        candles = await self.fetch_all(active)
        self.last_candles = candles   # reused for the brief's chart snapshot
        self.refresh_trading_hours(active)
        try:                                   # S7.09: daily/weekly/monthly/quarterly review checks (report only)
            from src.ops import reviews as RVW
            RVW.run_due(self.conn)
        except Exception:
            traceback.print_exc()
        quotes = get_quotes(self.conn)
        stats = get_setup_stats(self.conn)
        exec_tf = self.wl.get("execution_timeframe", "H1")
        from src.analyst import context_model as CM
        ctx_model = CM.load(self.conn)
        from src.governance import gate as GATE
        try:   # point-in-time inputs for every hard gate, gathered once per scan
            self.gov_env = GATE.Env.load(self.conn, settings, getattr(self.source, "name", None), last_cycle_at=None)
        except Exception:
            traceback.print_exc()
            self.gov_env = None    # no env -> no decisions -> nothing is eligible (fail closed)

        # first pass: technical reads, so fundamentals can use cross-asset context
        from src.analyst.technical import Features, read_at
        reads_by_code = {}
        for m in active:
            c = candles.get(m["code"], {})
            from src.ingest.quality import closed_bars
            fin = {tf: closed_bars(v or [], tf)[0] for tf, v in c.items()}       # finished bars only (K06)
            reads_by_code[m["code"]] = {tf: read_at(Features(v), len(v) - 1, tf) for tf, v in fin.items() if v and len(v) >= 60}

        previous = latest_analyses(self.conn)
        last_dec = {d["code"]: d for d in reversed(list_decisions(self.conn, limit=200)) if d["code"]}
        reports, n_setups, errors = {}, 0, []
        self._pending_alerts = []
        setups_off = settings.get("setups_off") or {}
        for m in active:
            await self.breathe()
            code = m["code"]
            m = {**m, "setups_off": setups_off.get(code, [])}
            try:
                fund = instrument_fundamentals(m, self.calendar, reads_by_code)
                live = (quotes.get(code) or {}).get("price")
                rep = analyse_instrument(m, candles.get(code, {}), exec_tf, fund, stats, live_price=live, ctx_model=ctx_model)
                self.apply_strategy(rep, m, candles.get(code, {}), settings, stats)
                self.apply_research(rep, m, candles.get(code, {}), settings, candles)
                self.structure_context(rep, candles.get(code, {}), settings)
                self.size_candidates(rep, m, settings, candles.get(code, {}))
                try:      # K10-a observation quality: the execution series' own quality grade
                    from src.ingest.quality import check as _qcheck
                    rep["data_quality"] = _qcheck((candles.get(code, {}) or {}).get(exec_tf) or [], exec_tf, m.get("kind") or "",
                                                 hours=(kv_get(self.conn, "trading_hours", {}) or {}).get(code))
                except Exception:
                    pass
                if self.gov_env is not None:
                    try:
                        GATE.evaluate_report(self.gov_env, rep, m, candles.get(code, {}))
                    except Exception:
                        traceback.print_exc()
                    await self.agent_reviews(rep, m, candles.get(code, {}), settings)
                if rep.get("day_open"):
                    self.day_open[code] = rep["day_open"]
                best = rep["candidates"][0] if rep["candidates"] else None
                prev_best = (previous.get(code) or {}).get("candidates", [None])
                prev_best = prev_best[0] if prev_best else None
                changed = bool(best) and (not prev_best or prev_best["setup"] != best["setup"]
                                          or prev_best["direction"] != best["direction"])
                if settings.get("llm_narratives") and llm.available() and (changed or not (previous.get(code) or {}).get("narrative")):
                    rep["narrative"] = await asyncio.to_thread(llm.narrative, rep)
                elif previous.get(code, {}).get("narrative") and not changed:
                    rep["narrative"] = previous[code]["narrative"]
                aid = save_analysis(self.conn, code, cycle_id, rep)
                reports[code] = rep
                d = decision_for(rep)
                prev = last_dec.get(code)
                if not prev or prev["action"] != d["action"] or (now() - datetime.fromisoformat(prev["created_at"])) > timedelta(hours=4):
                    add_decision(self.conn, d["action"], d["tone"], d["explanation"], code=code,
                                 confidence=d["confidence"], analysis_id=aid)
                if best and best["confidence"] >= 55:
                    n_setups += 1
                    key = f"{code}:{best['setup']}:{best['direction']}:{round(best['entry'] / (rep['atr'] or 1))}"
                    dup = similar_plan_exists(self.conn, code, best["setup"], best["direction"], best["entry"],
                                              0.25 * (rep.get("atr") or 0))
                    if not dup and record_plan(self.conn, key, code, best, rep["digits"], aid):
                        print(f"{code}: logged {best['grade']}-grade plan for forward tracking")
                        from src.analyst import paper
                        from src.store.db import list_plans
                        pid = (list_plans(self.conn, code, 1) or [{}])[0].get("id")
                        try:   # forward outcome on the shared, cost-aware simulator (engine-versioned)
                            from src.governance import forward as FWD
                            q = quotes.get(code) or {}
                            spr = (q["ask"] - q["bid"]) if q.get("ask") and q.get("bid") and q["ask"] >= q["bid"] else None
                            FWD.tag_plan(self.conn, pid, (best.get("decision") or {}).get("signal_id"), spr, rep.get("atr"),
                                         now().isoformat())
                        except Exception:
                            traceback.print_exc()
                        spec = (kv_get(self.conn, "symbol_specs", {}) or {}).get(code)
                        paper.open_for_plan(self.conn, pid, code, best, spec, settings.get("risk_pct", 1.0))
                if state == "RUNNING" and best:
                    self.maybe_alert(rep, best, settings, candles.get(code, {}))
                self.source.errors.pop(code, None)
            except Exception as e:
                errors.append(f"{code}: {e}")
                self.source.errors[code] = str(e)
                traceback.print_exc()

        self.flush_setup_alerts(settings)
        self.watch_my_strategies(candles, reports, settings, stats, active, state)
        self.update_correlations(candles)
        await self.resolve_plans(candles)
        self.paper_rules(candles, active)
        kv_set(self.conn, "sparklines", {c: [round(x["close"], 6) for x in (tfs.get("H1") or [])[-48:]]
                                         for c, tfs in candles.items()})
        secs = (now() - t0).total_seconds()
        add_decision(self.conn, f"CYCLE — {len(reports)} instruments analysed", "b",
                     f"Full multi-timeframe pass ({', '.join(self.wl['timeframes'])}) in {secs:.1f}s. "
                     f"{n_setups} actionable setup(s) at ≥55% confidence." +
                     (f" Errors: {'; '.join(errors[:3])}" if errors else "") +
                     ("" if state == "RUNNING" else " Alerts muted (Kora paused)."))
        moved = self.__dict__.pop("_bars_moved", None) or {}
        kv_set(self.conn, "last_cycle", {"id": cycle_id, "at": now().isoformat(), "seconds": secs,
                                         "instruments": len(reports), "setups": n_setups, "errors": errors,
                                         "bars_downloaded": moved.get("downloaded"), "candle_requests": moved.get("requests")})
        self.last_cycle = now()
        self.governance_sweep(cycle_id, reports, secs)
        prune_analyses(self.conn)
        try:   # external heartbeat (optional): lets a monitor outside this PC notice when Kora stops
            from src.ops import health as HL
            if os.environ.get("KORA_HEARTBEAT_URL"):
                await asyncio.to_thread(HL.ping, HL.health(self.conn))
        except Exception:
            traceback.print_exc()

    def governance_sweep(self, cycle_id: str, reports: dict, secs: float):
        """Per-scan decision counts (bounded diagnostics), automatic qualification of scopes whose
        cost-aware forward record passes every gate, and automatic quarantine of approved scopes whose
        record turns. Never approves anything."""
        try:
            from src.governance import ledger as GL
            from src.governance import lifecycle as LC
            from src.governance import policy as GP
            counts: dict = {}
            for r in reports.values():
                st = (r.get("decision") or {}).get("status", "NONE")
                counts[st] = counts.get(st, 0) + 1
            GL.record_scan(self.conn, cycle_id, counts, secs)
            rows = self.conn.execute(
                "SELECT setup, code, COUNT(*) n FROM kora_plans WHERE engine_version IS NOT NULL AND status IN ('won','lost','expired') "
                "GROUP BY setup, code HAVING n >= ?", (GP.REVIEW_MIN_N,)).fetchall()
            for r in rows:
                LC.qualify(self.conn, LC.scope_of(r["setup"], r["code"]))
            for (sc,) in self.conn.execute("SELECT DISTINCT scope FROM gov_lifecycle_events WHERE to_state = 'APPROVED'").fetchall():
                why = LC.watch_quarantine(self.conn, sc)
                if why:
                    add_decision(self.conn, f"QUARANTINE — {sc}", "r", f"Approved setup suppressed automatically: {why}.")
        except Exception:
            traceback.print_exc()

    def apply_strategy(self, rep: dict, meta: dict, candles: dict, settings: dict, stats: dict):
        """Your saved strategy for this instrument: 'kora' leaves Kora's plans,
        'mine' replaces them with your strategy's, 'both' ranks them together."""
        from src.analyst import strategies as ST
        mode = ST.mode_for(settings, meta["code"])
        for c in rep["candidates"]:
            c.setdefault("source", "kora")
        rep["mode"] = mode
        st = ST.active_for(settings, meta["code"])
        if mode == "kora" or not st:
            return
        tf = st["params"]["entry_tf"]
        c = candles.get(tf) or []
        try:
            rep["strategy"] = {"id": st["id"], "name": st["name"], "tf": tf, **ST.live_state(c, st, meta)}
            mine = ST.live_candidates(c, st, meta, stats)
        except Exception as e:
            rep["strategy"] = {"id": st["id"], "name": st["name"], "tf": tf, "ok": False, "text": f"error: {e}"}
            mine = []
        digits = rep["digits"]
        for m in mine:
            m["grade"] = "A" if m["confidence"] >= 70 else "B" if m["confidence"] >= 55 else "C"
            m["timeframe"] = tf
            m["distance_atr"] = round(abs((rep["price"] or m["entry"]) - m["entry"]) / (rep["atr"] or 1), 2)
            m["title"] = f"{m['setup_name']} — {m['direction'].upper()} {meta['code']}"
            m["levels_text"] = (f"Entry {m['entry']:,.{digits}f} (market) · SL {m['stop']:,.{digits}f} · TP1 {m['tp1']:,.{digits}f} (1R) · "
                                f"TP2 {m['tp2']:,.{digits}f} (2R) · Exit: {m['exit_rule']}")
        cands = mine if mode == "mine" else rep["candidates"] + mine
        cands.sort(key=lambda x: -x["confidence"])
        rep["candidates"] = cands
        best = cands[0] if cands else None
        if best and best.get("source") == "mine":
            rep["headline"] = f"{best['setup_name']} {best['direction']} · score {best['confidence']}"
            rep["verdict"] = (f"{'Signal' if best['confidence'] >= 55 else 'Marginal'}: your strategy ({st['name']}) signals "
                              f"{best['direction']} — setup score {best['confidence']}. Exit plan: {best['exit_rule']}. "
                              "Not yet checked against the live gates.")
            rep["verdict_tone"] = "a"
        elif mode == "mine":
            rep["headline"] = f"{st['name']}: no signal"
            rep["verdict"] = f"Your strategy has no signal on {tf}. {rep['strategy'].get('text', '')}"
            rep["verdict_tone"] = "r"

    def apply_research(self, rep: dict, meta: dict, candles: dict, settings: dict, all_candles: dict | None = None):
        """Strategies that passed Kora's out-of-sample research join Kora's own plans."""
        if not settings.get("research_live", True) or rep.get("mode") == "mine":
            return
        from src.analyst import research
        store = kv_get(self.conn, "research")
        if not store:
            return
        try:
            extra = research.research_candidates(candles, meta["code"], meta, store, all_candles)
        except Exception as e:
            print(f"research candidates failed for {meta['code']}: {e}", file=sys.stderr)
            return
        d = rep["digits"]
        for m in extra:
            m["grade"] = "A" if m["confidence"] >= 70 else "B" if m["confidence"] >= 55 else "C"
            m["distance_atr"] = 0
            m["title"] = f"{m['setup_name']} — {m['direction'].upper()} {meta['code']}"
            m["levels_text"] = (f"Entry {m['entry']:,.{d}f} (market) · SL {m['stop']:,.{d}f} · TP1 {m['tp1']:,.{d}f} ({m['rr1']}R) · "
                                f"TP2 {m['tp2']:,.{d}f} ({m['rr2']}R) · Exit: {m['exit_rule']}")
        if extra:
            rep["candidates"] = sorted(rep["candidates"] + extra, key=lambda x: -x["confidence"])

    def structure_context(self, rep: dict, candles: dict, settings: dict):
        """Structure reasons on every plan (yours and research ones too), plus alerts on
        structure events: CHoCH, liquidity sweeps, first touch of a fresh zone."""
        from src.analyst import structure as SM
        struct = rep.get("structure") or {}
        for c in rep["candidates"]:
            if c.get("source", "kora") == "kora":
                continue
            st = struct.get(c.get("timeframe") or rep["exec_tf"]) or struct.get(rep["exec_tf"]) or {}
            if c.get("timeframe") and c["timeframe"] not in struct and candles.get(c["timeframe"]):
                try:
                    st = SM.analyse(candles[c["timeframe"]])["state"]
                except Exception:
                    pass
            pro, con, _ = SM.confluence(st, c["direction"])
            c["confluence"] = list(c.get("confluence") or []) + [f"Structure: {p}" for p in pro]
            c["against"] = list(c.get("against") or []) + [f"Structure: {p}" for p in con]
        if not (settings.get("notify") or {}).get("structure", True) or not struct:
            return
        from src.analyst import notify
        stamp = (candles.get("M15") or candles.get(rep["exec_tf"]) or [{}])[-1].get("time", "")[:13]
        for tf, st in struct.items():
            if tf == "H4":
                continue
            for key, msg in SM.events(st, rep["code"], tf):
                notify.notify_once(self.conn, f"struct:{key}:{stamp}", f"KORA · structure · {msg}", within_hours=12)

    def size_candidates(self, rep: dict, meta: dict, settings: dict, candles_by_tf: dict | None = None):
        """Attach lots / $ risk / margin / tradability and a 0-10 rating to every plan, and - for plans
        the minimum lot can't fit - a precision (lower-timeframe) version that does."""
        from src.analyst import small_account as SA
        from src.analyst.sizing import rating, size_plan
        acct = kv_get(self.conn, "account", {}) or {}
        spec = (kv_get(self.conn, "symbol_specs", {}) or {}).get(rep["code"])
        ltf, ltf_atr = SA.lower_tf_atr(candles_by_tf or {}, rep.get("exec_tf", "H1"))
        for c in rep["candidates"]:
            mpl = None
            if hasattr(self.source, "margin_per_lot"):
                try:
                    mpl = self.source.margin_per_lot(meta["symbol"], c["direction"], c["entry"])
                except Exception:
                    mpl = None
            c["sizing"] = size_plan(c, spec, acct.get("equity"), settings.get("risk_pct", 1.0),
                                    acct.get("free_margin"), mpl, settings.get("max_risk_pct", 3.0))
            if settings.get("growth_mode", True):
                pr = SA.precision(c, c["sizing"], acct.get("equity"), settings.get("max_risk_pct", 3.0),
                                  ltf_atr, ltf, rep.get("digits", 2))
                if pr:
                    c["precision"] = pr
            c["fit"] = SA.fit(c)
            c["rating"] = rating(c)

    def maybe_alert(self, rep: dict, best: dict, settings: dict, candles: dict | None = None):
        """Policy P1: a setup alert goes out only for a candidate whose decision is ELIGIBLE FOR REVIEW
        (approved scope + every hard gate passed this scan). Your experimental exceptions may send a
        clearly labelled WATCH note. Everything else is tracked silently."""
        thr = settings["alert_threshold"]
        n = settings["notify"]
        from src.governance import gate as GATE
        live = [c for c in rep.get("candidates") or [] if GATE.eligible(c)]
        if not live:
            self.maybe_watch_exception(rep, settings)
            return
        best = live[0]
        if best["confidence"] >= thr and n.get("setups") and n.get("focused", True):
            # focused mode: collect this cycle's candidates, send only the best one afterwards
            if best.get("grade") == "A" or (best.get("rating") or 0) >= 7:
                getattr(self, "_pending_alerts", []).append((rep, best, candles))
            return
        if best["confidence"] >= thr and n.get("setups"):
            key = f"setup:{rep['code']}:{best['setup']}:{best['direction']}:{round(best['entry'] / (rep['atr'] or 1))}"
            photo = None
            if n.get("snapshots", True):
                from src.analyst import snapshot
                photo = lambda: snapshot.photos_for(rep, best, candles, settings)   # noqa: E731 - only rendered if it'll be sent
            if self._deliver_ok(rep, best) and notify.notify_once(self.conn, key, notify.setup_message(rep, best),
                                                                  html=notify.setup_message_html(rep, best), photo=photo):
                self._mark_alerted(best)
        elif 55 <= best["confidence"] < thr and n.get("watch"):
            key = f"watch:{rep['code']}:{best['setup']}:{best['direction']}"
            notify.notify_once(self.conn, key, f"KORA · watch · {rep['code']} {best['direction']} "
                                               f"({best['setup_name']}, score {best['confidence']}) — {best['levels_text']}")

    def flush_setup_alerts(self, settings: dict):
        """Focused mode: one message per scan at most - the best fresh A-grade setup - with a cooldown
        per market+direction and a daily cap, so you always know which one matters."""
        pend = getattr(self, "_pending_alerts", [])
        self._pending_alerts = []
        if not pend:
            return
        n = settings["notify"]
        cool = n.get("cooldown_hours", 6)
        fresh = [(r, c, cd) for r, c, cd in pend if not notify.sent_since(self.conn, f"setup:{r['code']}:%:{c['direction']}", cool)]
        fresh = [x for x in fresh if self._deliver_ok(x[0], x[1])]       # S1: paused / expired / blocked now -> held
        if not fresh or notify.sent_since(self.conn, "setup:%", 24) >= n.get("max_setups_day", 4):
            return
        fresh.sort(key=lambda x: (-(x[1].get("rating") or 0), -x[1]["confidence"]))
        rep, best, candles = fresh[0]
        others = [f"{r['code']} {c['direction']} ({c['grade']}, score {c['confidence']})" for r, c, _ in fresh[1:4]]
        key = f"setup:{rep['code']}:{best['setup']}:{best['direction']}"
        html = notify.setup_message_html(rep, best)
        if others:
            html += "\n\n<i>Also forming (not alerting): " + notify.esc(", ".join(others)) + " - details in the hub.</i>"
        photo = None
        if n.get("snapshots", True):
            from src.analyst import snapshot
            photo = lambda: snapshot.photos_for(rep, best, candles, settings)   # noqa: E731
        if notify.notify_once(self.conn, key, notify.setup_message(rep, best), within_hours=cool, html=html, photo=photo):
            self._mark_alerted(best)
            try:   # K05: one-tap feedback on the alert itself
                from src.analyst import telegram_bot as TB
                sid = (best.get("decision") or {}).get("signal_id")
                if sid:
                    notify.send_buttons(f"How was this {rep['code']} alert?", TB.feedback_markup(sid))
            except Exception:
                traceback.print_exc()

    def _deliver_ok(self, rep: dict, cand: dict, want: str = "eligible") -> bool:
        """S1.09/S1.10: the last check before a setup alert leaves, run at the moment of sending (so a retry, which is
        a later attempt, is checked again). Holds it if a pause covers it, if it expired while queued, or if any
        blocker applies now (the decision is re-run on a fresh snapshot when the cycle has one). Position warnings
        never come through here: they keep going during a pause."""
        from src.governance import pause as PZ
        d = cand.get("decision") or {}
        t = now()
        try:
            hold = PZ.blocking(self.conn, d.get("scope"), rep.get("code"), t)
        except Exception:
            traceback.print_exc()
            hold = [{"scope": "*", "cause": "pause state unreadable", "kind": "manual", "at": t.isoformat()}]   # fail closed
        if hold:
            self._held(rep, cand, "paused: " + hold[0]["cause"])
            return False
        exp = d.get("expires_at")
        try:
            if exp and datetime.fromisoformat(exp) <= t:
                self._held(rep, cand, "expired while queued")
                return False
        except ValueError:
            return False
        env = getattr(self, "gov_env", None)
        if env is not None:
            try:
                from src.governance import gate as GATE
                fresh_env = GATE.Env.load(self.conn, settings=getattr(env, "settings", None), source=getattr(env, "source", None),
                                          now=t)
                probe = dict(cand)
                probe.pop("decision", None)
                meta = by_code_safe().get(rep["code"]) or {"code": rep["code"], "kind": rep.get("kind")}
                fd = GATE.evaluate_candidate(fresh_env, rep, meta, probe, cand.get("timeframe") or rep.get("exec_tf") or "H1",
                                             d.get("data_asof"), record=False)
            except Exception as e:
                traceback.print_exc()
                self._held(rep, cand, f"re-check failed: {e}")
                return False
            ok = fd.get("actionable") if want == "eligible" else (
                fd.get("status") == "WATCH" and "EXCEPTION_WATCH_ONLY" in {r["code"] for r in fd.get("reasons") or []})
            if not ok:
                self._held(rep, cand, "blocked at send time: " + (fd.get("summary") or fd.get("status") or ""))
                return False
        return True

    def _held(self, rep: dict, cand: dict, why: str) -> None:
        from src.store.db import kv_get, kv_set
        try:
            log = kv_get(self.conn, "alerts_held", []) or []
            log.append({"at": now().isoformat(timespec="seconds"), "code": rep.get("code"), "direction": cand.get("direction"),
                        "setup": cand.get("setup_name") or cand.get("setup"),
                        "signal_id": (cand.get("decision") or {}).get("signal_id"), "why": why[:200]})
            kv_set(self.conn, "alerts_held", log[-100:])
        except Exception:
            traceback.print_exc()

    def _mark_alerted(self, cand: dict):
        d = cand.get("decision") or {}
        if d.get("decision_id"):
            try:
                from src.governance import ledger as GL
                GL.mark_alerted(self.conn, d["decision_id"])
            except Exception:
                traceback.print_exc()

    def maybe_watch_exception(self, rep: dict, settings: dict):
        """Your experimental exceptions: a labelled WATCH note (demo / paper only), once per signal."""
        from src.governance import policy as GP
        if not GP.setting(settings.get("governance"), "notify_exceptions") or not settings["notify"].get("setups"):
            return
        for c in rep.get("candidates") or []:
            d = c.get("decision") or {}
            codes = {r["code"] for r in d.get("reasons") or []}
            if d.get("status") != GP.WATCH or "EXCEPTION_WATCH_ONLY" not in codes or not d.get("signal_id"):
                continue
            from src.governance import ledger as GL
            if GL.was_alerted(self.conn, d["signal_id"]):
                continue
            text = notify.exception_watch_message(rep, c, d, settings)
            if self._deliver_ok(rep, c, want="exception") and notify.notify_once(self.conn, f"watchx:{d['signal_id']}", text,
                                                                                 within_hours=24):
                self._mark_alerted(c)
            return

    async def _switch_to(self, name: str, why: str):
        from src.live.sources import DerivSource, MT5Source
        new = MT5Source(self.all_instruments) if name == "mt5" else DerivSource(self.all_instruments)
        if hasattr(new, "set_live"):
            new.set_live(getattr(self.source, "live", None))
        await new.start()
        old, self.source = self.source, new
        try:
            await old.close()
        except Exception:
            pass
        self._mt5_down_since = None
        print(f"Data source switched to {name}: {why}")
        try:   # K06-d / K03-e: an automatic fallback is a degraded feed and an incident until MT5 is back
            from src.governance import registry as RG
            fallback = name != "mt5" and "MT5 stopped" in why
            kv_set(self.conn, "feed_state", {"source": name, "fallback": fallback, "since": now().isoformat(), "why": why})
            if fallback:
                RG.open_incident(self.conn, "feed_fallback", "mt5", why)
            elif name == "mt5":
                RG.resolve_incident(self.conn, "feed_fallback", "mt5", "MT5 answered again; back on your terminal's prices")
        except Exception:
            traceback.print_exc()
        add_decision(self.conn, f"FEED — now using {'your MT5 terminal' if name == 'mt5' else 'the Deriv public feed'}", "b", why)
        if name == "mt5":
            self.sync_history(days=365)

    async def maybe_switch_source(self):
        """Auto mode: use MT5 whenever it's open and logged in, and fall back to Deriv's free feed when it isn't.
        Kora no longer needs a restart after you open MT5."""
        if (os.environ.get("KORA_DATA_SOURCE") or "auto").lower() != "auto":
            return
        from src.ingest import mt5_local
        if not mt5_local.available():
            return
        try:
            if self.source.name == "mt5":
                if self._mt5_down_since and now() - self._mt5_down_since > timedelta(minutes=2):
                    await self._switch_to("deriv", "MT5 stopped answering for 2 minutes (closed or disconnected). "
                                                   "Prices and analysis continue on the Deriv feed; I'll switch back as soon as MT5 is available.")
                return
            if self.source.name not in ("deriv", "metaapi"):
                return
            h = await asyncio.to_thread(mt5_local.health)
            kv_set(self.conn, "mt5_probe", {"at": now().isoformat(), "ok": bool(h.get("terminal")), "broker": h.get("broker"),
                                             "error": h.get("error")})
            if h.get("terminal"):
                await self._switch_to("mt5", "Your MT5 terminal is available, so I'm reading prices, positions and history straight from it.")
        except Exception as e:
            kv_set(self.conn, "mt5_probe", {"at": now().isoformat(), "ok": False, "error": str(e)})

    def watch_my_strategies(self, candles, reports, settings, stats, active, state):
        """Scan every saved strategy of yours, forward-test its signals, and message new ones with Kora's take."""
        from src.analyst import strategy_watch as SW
        try:
            cat = {m["code"]: m for m in active}
            SW.resolve(self.conn, candles)
            from src.analyst import autopilot as AP
            fresh = SW.scan(self.conn, candles, reports, settings, stats, list(cat), cat, AP.strategies(self.conn))
        except Exception:
            traceback.print_exc()
            return
        n = settings["notify"]
        if state != "RUNNING" or not n.get("my_strategies", True):
            return
        cool = n.get("cooldown_hours", 6)
        for e in fresh:
            s = e["signal"]
            d = self.decide_strategy_signal(e, cat.get(e["code"]) or {}, settings, candles)
            if not d.get("actionable"):
                continue                 # not approved / blocked: tracked and forward-tested, not alerted
            if notify.sent_since(self.conn, "mysig:%", 24) >= 8:
                break
            key = f"mysig:{e['strategy']}:{e['code']}:{s['direction']}"
            from src.governance import pause as PZ
            if PZ.blocking(self.conn, d.get("scope"), e["code"], now()):
                self._held({"code": e["code"]}, {"direction": s["direction"], "setup_name": e["name"], "decision": d}, "paused")
                continue
            notify.notify_once(self.conn, key, SW.message(e, html=False), within_hours=cool, html=SW.message(e))
            add_decision(self.conn, f"YOUR STRATEGY — {e['name']}: {e['code']} {s['direction']}", "b",
                         " ".join(s.get("feedback") or [])[:600], code=e["code"])

    def decide_strategy_signal(self, e: dict, meta: dict, settings: dict, candles: dict) -> dict:
        """Same decision policy for your strategies' signals as for Kora's own plans."""
        from src.governance import gate as GATE
        from src.governance import policy as GP
        if getattr(self, "gov_env", None) is None:
            return {"status": GP.DATA_UNAVAILABLE, "actionable": False}
        s = e["signal"]
        cand = {"setup": f"my:{e['strategy']}", "source": "mine", "strategy_id": e["strategy"], "setup_name": e["name"],
                "direction": s["direction"], "entry_type": "market", "entry": s["entry"], "stop": s["stop"],
                "tp1": s.get("tp1") or s["entry"], "tp2": s.get("tp2"), "confidence": s.get("confidence"),
                "rr1": round(abs((s.get("tp1") or s["entry"]) - s["entry"]) / (abs(s["entry"] - s["stop"]) or 1), 2)}
        rep = {"code": e["code"], "kind": meta.get("kind"), "exec_tf": e["tf"], "candidates": [cand],
               "digits": meta.get("digits", 2), "atr": None}
        try:
            self.size_candidates(rep, meta, settings, (candles or {}).get(e["code"], {}))
            d = GATE.evaluate_candidate(self.gov_env, rep, meta, cand, e["tf"],
                                        (((candles or {}).get(e["code"]) or {}).get(e["tf"]) or [{}])[-1].get("time"))
        except Exception:
            traceback.print_exc()
            return {"status": GP.NOT_ELIGIBLE, "actionable": False}
        s["decision"] = {k: d.get(k) for k in ("status", "label", "summary", "signal_id", "expires_at")}
        return d

    def evening_report_if_due(self):
        """The evening slot: the night brief Mon-Fri, the weekly recap on Saturday, nothing on rest days."""
        from src.analyst import briefing, evening
        kind = briefing.evening_due(self.conn)
        if not kind or self.control()["state"] == "STOPPED":
            return
        photo = (lambda: briefing.focus_snapshot(self.conn, getattr(self, "last_candles", None))) if kind == "night" else None
        _, text = briefing.send(self.conn, kind=kind, photo=photo, save=True)
        evening.store(self.conn, text)
        evening.mark_sent(self.conn)
        print(f"Sent the {'weekly recap' if kind == 'weekly' else 'night brief'}.")

    def line_alerts(self):
        """K13-b: your own price lines (informational). Each fires once; quiet hours and mute still apply."""
        from src.analyst import line_alerts as LA
        from src.store import candles as CS
        try:
            if not any(a["status"] == "active" for a in LA.listing(self.conn)):
                return
            src = getattr(self.source, "name", None)
            bars = (lambda code, tf: CS.load(src, code, tf, 6)) if src else None
            for a in LA.check(self.conn, get_quotes(self.conn), bars):
                notify.notify_once(self.conn, f"line:{a['id']}", a["message"], within_hours=24 * 30)
        except Exception:
            traceback.print_exc()

    def watch_positions(self):
        """Message about open positions only when the recommended next step changes."""
        from src.analyst import position_watch as PW
        from src.analyst import structure as SM
        settings = get_settings(self.conn)
        if not settings["notify"].get("positions", True) or self.control()["state"] == "STOPPED":
            return
        from src.store import accounts
        positions = accounts.all_positions(self.conn)
        st_all = kv_get(self.conn, "position_watch", {}) or {}
        live_ids = {str(p["id"]) for p in positions}
        st_all = {k: v for k, v in st_all.items() if k in live_ids}
        reps = latest_analyses(self.conn)
        cat = by_code_safe()
        cal = [e for e in (kv_get(self.conn, "calendar", []) or []) if e.get("impact") == "High"]
        for p in positions:
            pid = str(p["id"])
            st = st_all.get(pid, {})
            rep = reps.get(p.get("code"))
            struct = None
            cand = ((getattr(self, "last_candles", None) or {}).get(p.get("code")) or {})
            tf = (rep or {}).get("exec_tf") or "H1"
            if cand.get(tf) and len(cand[tf]) >= 60:
                try:
                    struct = SM.analyse(cand[tf])["state"]
                except Exception:
                    struct = None
            ccys = set((cat.get(p.get("code")) or {}).get("currencies", []))
            events = [e for e in cal if e.get("currency") in ccys]
            a = PW.assess(p, rep, struct, events, st)
            st["mfe_r"] = a["mfe_r"]
            if not st.get("intro"):
                st["intro"] = True
                if notify.channels() and notify.allowed(self.conn):
                    notify.send(PW.intro(p, a, rep, html=False), "Kora", html=PW.intro(p, a, rep))
            last, last_at = st.get("action", "HOLD"), st.get("sent_at")
            recent = last_at and (now() - datetime.fromisoformat(last_at)) < timedelta(minutes=30)
            changed = a["action"] != last and a["severity"] > 0
            escalated = a["severity"] > ACT_SEV.get(last, 0)
            if changed and (escalated or not recent):
                prio = "critical" if a["action"] == "CLOSE" else "normal"
                if notify.channels() and notify.allowed(self.conn, prio):
                    if notify.send(PW.message(p, a, html=False), f"Kora · {p['code']}", html=PW.message(p, a)):
                        st["sent_at"] = now().isoformat()
                        add_decision(self.conn, f"POSITION — {p['code']} {p['direction']}: {a['headline']}", "a" if a["severity"] < 3 else "r",
                                     " ".join(a["reasons"][:3]), code=p.get("code"))
                st["action"] = a["action"]
            elif a["action"] == "HOLD":
                st["action"] = "HOLD"     # back to calm: a later warning is news again
            st["last"] = {k: a[k] for k in ("action", "r", "reasons")}
            st_all[pid] = st
        kv_set(self.conn, "position_watch", st_all)

    async def resolve_plans(self, candles):
        """Forward-test every open Kora plan against the H1 candles printed since
        (fetching history for instruments that have left the watchlist)."""
        from src.analyst.config import by_code
        cat = by_code()
        for p in open_plans(self.conn):
            h1 = (candles.get(p["code"]) or {}).get("H1")
            if not h1 and p["code"] in cat:
                try:
                    h1 = await self.source.candles(cat[p["code"]]["symbol"], "H1", 120)
                except Exception:
                    h1 = None
            if not h1:
                continue
            if p.get("engine_version"):
                try:
                    from src.governance import forward as FWD
                    o = FWD.resolve(h1, p)
                except Exception:
                    traceback.print_exc()
                    o = None
                if not o:
                    continue
                FWD.store_plan_outcome(self.conn, p["id"], o)
                rr = f"{o['net_r']:+.2f}R net" if o.get("net_r") is not None else "no fill"
                add_decision(self.conn, f"RESULT — {p['code']} {p['direction']} {p['setup_name']}: {o['status']} ({rr})",
                             "g" if (o.get("net_r") or 0) > 0 else "r" if o.get("net_r") is not None else "b",
                             f"Plan logged {p['created_at'][:16]} UTC. Resolved on simulator {p['engine_version']} "
                             f"(conservative costs; exit: {o.get('exit_reason')}"
                             + (", ambiguous bar - stop assumed first" if o.get("ambiguous") else "")
                             + (", spread unknown - excluded from qualification" if not o.get("cost_known") else "") + ").",
                             code=p["code"])
                continue
            res = resolve_plan(h1, p["created_at"], p)
            if res:
                status, r = res
                resolve_plan_row(self.conn, p["id"], status, r)
                rr = f"{r:+.2f}R" if r is not None else "n/a"   # a limit that never filled has no R
                word = {"won": f"hit TP1 for {rr}", "lost": "stopped out (-1R)", "not_filled": "limit never filled",
                        "expired": f"expired after 48 bars at {rr}"}.get(status, status)
                add_decision(self.conn, f"RESULT — {p['code']} {p['direction']} {p['setup_name']} {word}",
                             "g" if status == "won" else "r" if status == "lost" else "b",
                             f"Plan logged {p['created_at'][:16]} UTC ({p['grade']}-grade, {p['confidence']:.0f}%): entry "
                             f"{p['entry']:.{p['digits']}f}, SL {p['stop']:.{p['digits']}f}, TP1 {p['tp1']:.{p['digits']}f}. "
                             f"Outcome: {word}. This feeds Kora's forward track record.", code=p["code"])
        try:   # the brief's suggestions: what you did with them (auto-logged from your trades) and how they did
            from src.analyst import follow as FW
            from src.store import accounts as AC
            FW.auto_match(self.conn, get_trades(self.conn), AC.all_positions(self.conn))
            FW.resolve(self.conn, candles)
            from src.dashboard import data as D
            from src.governance import registry as RG
            reg = AC.registry(self.conn)
            RG.link_trades(self.conn, get_trades(self.conn), D.symbol_to_code(), lambda a: AC.kind(reg, a))
            from src.governance import execution as EX      # S3: per-leg fill quality from your read-only deals
            EX.sync(self.conn, get_trades(self.conn), D.symbol_to_code(), lambda a: AC.kind(reg, a))
        except Exception as e:
            print(f"brief follow-through update failed: {e}", file=sys.stderr)

    def update_correlations(self, candles):
        series = {}
        for code, tfs in candles.items():
            h1 = tfs.get("H1") or []
            if len(h1) > 60:
                series[code] = {c["time"]: c["close"] for c in h1[-220:]}
        codes = list(series)
        common = sorted(set.intersection(*(set(s) for s in series.values()))) if series else []
        rets = {c: ta.returns([series[c][t] for t in common]) for c in codes}
        matrix = {a: {b: ta.correlation(rets[a], rets[b]) for b in codes} for a in codes}
        kv_set(self.conn, "correlations", {"codes": codes, "matrix": matrix, "bars": len(common), "tf": "H1"})

    # ---------------------------------------------------------- housekeeping
    async def refresh_calendar(self):
        try:
            cal = await asyncio.to_thread(fetch_calendar)
            if cal:
                self.calendar = cal
                kv_set(self.conn, "calendar", cal)
            self.last_calendar = now()
        except Exception as e:
            print(f"calendar refresh failed: {e}", file=sys.stderr)

    def news_alerts(self):
        settings = get_settings(self.conn)
        if not settings["notify"].get("news") or self.control()["state"] != "RUNNING":
            return
        ccys = {c for m in instruments(False, settings) for c in m.get("currencies", [])}
        for e in self.calendar:
            if e["impact"] != "High" or e["currency"] not in ccys:
                continue
            mins = (datetime.fromisoformat(e["time"]) - now()).total_seconds() / 60
            if 0 < mins <= 15:
                notify.notify_once(self.conn, f"news:{e['currency']}:{e['title']}:{e['time']}",
                                   f"KORA · high-impact news in {int(mins)} min: {e['currency']} {e['title']} "
                                   f"(fcst {e['forecast'] or '—'}, prev {e['previous'] or '—'}). "
                                   f"Expect a volatility spike on gold/silver/FX.", within_hours=24)

    def send_brief_if_due(self):
        from src.analyst import briefing
        slot = briefing.due(self.conn)
        if not slot or self.control()["state"] == "STOPPED":
            return
        ok, _ = briefing.send(self.conn, photo=lambda: briefing.focus_snapshot(self.conn, getattr(self, "last_candles", None)))
        if ok:
            print(f"Sent the {slot} brief.")
        briefing.mark_sent(self.conn, slot)  # mark even with no channel, so it doesn't retry all window

    def risk_alerts(self):
        settings = get_settings(self.conn)
        if not settings["notify"].get("risk"):
            return
        for p in kv_get(self.conn, "positions", []) or []:
            if not p.get("stop_loss"):
                notify.notify_once(self.conn, f"nosl:{p['id']}",
                                   f"KORA · risk · {p['code']} {p['direction']} {p['volume']} has NO stop-loss - "
                                   f"its downside is uncapped.", within_hours=24)

    async def snapshot_trades(self, limit: int = 5):
        """Store an H1 candle window around each closed trade (journal thumbnails)."""
        have = get_trade_charts(self.conn)
        sym_ok = {m["symbol"] for m in self.all_instruments} | {m["code"] for m in self.all_instruments}
        todo = [t for t in reversed(get_trades(self.conn)) if t["id"] not in have and t["symbol"] in sym_ok][:limit]
        for t in todo:
            try:
                close = datetime.fromisoformat(t["close_time"])
                if close.tzinfo is None:
                    close = close.replace(tzinfo=timezone.utc)
                end = close + timedelta(hours=8)
                if end > now():
                    continue  # wait until the after-trade window has printed
                open_ = datetime.fromisoformat(t["open_time"])
                if open_.tzinfo is None:
                    open_ = open_.replace(tzinfo=timezone.utc)
                bars = int(max(24, min(200, (end - open_).total_seconds() / 3600 + 24)))
                c = await self.source.candles(t["symbol"], "H1", bars, end=end)
                save_trade_chart(self.conn, t["id"], "H1", c)
            except Exception as e:
                print(f"trade snapshot failed for {t['id']}: {e}", file=sys.stderr)

    # ------------------------------------------------------------------ main
    def purge_simulation(self):
        """Running on real data after a simulated session: drop everything the
        simulator wrote so no fake equity, plans or prices linger in the hub."""
        hb = kv_get(self.conn, "heartbeat") or {}
        trained_on = kv_get(self.conn, "trained_source")
        if self.source.name == "sim":
            return
        if hb.get("source") == "sim" or kv_get(self.conn, "account", {}).get("type") == "SIMULATED":
            for key in ("equity_history", "equity_peak", "equity_sod", "account", "positions", "sparklines",
                        "correlations", "last_cycle"):
                self.conn.execute("DELETE FROM kv WHERE key = ?", (key,))
            for table in ("analyses", "decisions", "quotes", "kora_plans", "alerts_sent"):
                try:
                    self.conn.execute(f"DELETE FROM {table}")
                except Exception:
                    pass
            self.conn.execute("DELETE FROM trades WHERE id LIKE 'sim:%'")
            self.conn.commit()
            print("Cleared data left over from simulation mode.")
        if trained_on == "sim":
            self.conn.execute("DELETE FROM setup_stats")
            self.conn.commit()
            print("Calibration was trained on simulated data - cleared. Run scripts/train_kora.py on real history.")

    def sweep_markets(self) -> None:
        """Keep H1/H4/D1 of all ~95 Deriv markets in the candle store (src/ingest/allmarkets.py), so any market's chart
        and research are ready without streaming its price. Off in the sandbox (sim) or with all_markets_history off."""
        if self.source.name == "sim" or not get_settings(self.conn).get("all_markets_history", True):
            return
        try:
            if getattr(self, "_sweep", None) is None:
                from src.ingest import allmarkets as AM
                self._sweep = AM.Sweep(self.all_instruments)
            self._sweep.kick(self.conn)
        except Exception:
            traceback.print_exc()

    def sync_history(self, days: int = 30):
        """Mirror closed trades from the MT5 terminal into the trades table."""
        if self.source.name != "mt5":
            return
        try:
            from src.ingest import mt5_local
            from src.store.db import upsert_trades
            trades = mt5_local.fetch_trades(now() - timedelta(days=days), now() + timedelta(days=1))
            if trades:
                upsert_trades(self.conn, trades)
            kv_set(self.conn, "history_sync", {"at": now().isoformat(), "trades": len(trades), "days": days})
            # deposits / withdrawals, so the drawdown figure doesn't mistake them for gains or losses (review A27)
            from src.governance import drawdown as DD
            login = str((kv_get(self.conn, "account") or {}).get("login") or "")
            prev = kv_get(self.conn, "cash_flows") or {}
            old = prev.get("flows") if prev.get("login") == login else []
            new = mt5_local.fetch_cash_flows(now() - timedelta(days=days), now() + timedelta(days=1))
            kv_set(self.conn, "cash_flows", {"synced_at": now().isoformat(), "login": login,
                                             "flows": DD.merge_flows(old, new)})
        except Exception as e:
            print(f"history sync failed: {e}", file=sys.stderr)

    async def run(self):
        from src.live.sources import resolve_source_name
        print(f"Kora starting - data source: {self.source.name} (KORA_DATA_SOURCE={os.environ.get('KORA_DATA_SOURCE') or 'auto'}). "
              "Analysis only, never places orders.")
        if self.source.name == "deriv":
            print("  Using Deriv's free public feed: prices and candles only, no account data. Open your MT5 "
                  "terminal and restart Kora to mirror your account (run scripts/doctor.py if MT5 is open).")
        from src.analyst import keepawake, telegram_bot
        keepawake.enable()
        telegram_bot.start_in_background()
        await self.source.start()
        self.purge_simulation()
        try:
            from src.analyst import strategy_fixes
            for msg in (strategy_fixes.apply(self.conn), strategy_fixes.add_gold_daily(self.conn), strategy_fixes.update_gold_daily(self.conn), strategy_fixes.gold_daily_retest(self.conn)):
                if msg:
                    print(msg)
        except Exception as e:
            print(f"strategy update skipped: {e}", file=sys.stderr)
        try:
            from src.governance import lifecycle as LC
            n = LC.migrate_legacy_playbook(self.conn)
            if n:
                print(f"Policy P1: recorded {n} legacy playbook choice(s) in the governance ledger (none count as approvals).")
        except Exception as e:
            print(f"governance migration skipped: {e}", file=sys.stderr)
        try:   # K03-c: instrument registry, and the feed we start on (a fresh start is never a fallback)
            from src.governance import registry as RG
            RG.sync_instruments(self.conn, self.all_instruments)
            kv_set(self.conn, "feed_state", {"source": self.source.name, "fallback": False, "since": now().isoformat()})
        except Exception as e:
            print(f"registry sync skipped: {e}", file=sys.stderr)
        self.sync_history(days=365)
        if not kv_get(self.conn, "agent_control"):
            kv_set(self.conn, "agent_control", {"state": "RUNNING", "run_now": False})
        add_decision(self.conn, f"START — Kora service online ({self.source.name})", "b",
                     f"Scanning {len(self.wl_codes(get_settings(self.conn)))} markets ({len(self.all_instruments)} in the catalogue). Live feed every {FEED_SECONDS:.0f}s; "
                     f"analysis every {get_settings(self.conn)['interval_minutes']} min. Analysis only - no orders are ever placed.")
        tick = 0
        try:
            while True:
                try:
                    try:
                        self.write_feed()
                        self._db_ok()
                    except sqlite3.OperationalError as e:
                        if not self._db_busy(e):
                            raise
                    ctl = self.control()
                    if not self.last_calendar or now() - self.last_calendar > CALENDAR_REFRESH:
                        await self.refresh_calendar()
                    due = now() >= self.next_cycle_at()
                    if ctl["state"] != "STOPPED" and (due or ctl.get("run_now")):
                        if ctl.get("run_now"):
                            kv_set(self.conn, "agent_control", {**ctl, "run_now": False})
                        await self.cycle(ctl["state"])
                    if tick % 30 == 0:  # ~every minute
                        await self.refresh_live()
                        await self.maybe_switch_source()
                        try:
                            from src.analyst import journal as JR
                            from src.store import accounts as ACC
                            JR.record_open_positions(self.conn, ACC.all_positions(self.conn), (kv_get(self.conn, "account") or {}).get("equity"))
                        except Exception:
                            traceback.print_exc()
                        self.news_alerts()
                        self.risk_alerts()
                        self.line_alerts()
                        self.watch_positions()
                        self.send_brief_if_due()
                        self.evening_report_if_due()
                    if tick % 150 == 0 and tick:  # ~every 5 min
                        self.sync_history(days=7)
                    if tick % 900 == 0:  # ~every 30 min
                        await self.snapshot_trades()
                    if tick % 150 == 90 and not getattr(self, "_syncing_fb", False):   # ~every 5 min: feedback mirrors (off by default)
                        self._syncing_fb = True
                        asyncio.get_running_loop().run_in_executor(None, self._feedback_bg)
                    if tick % 30 == 20:   # ~every minute: a few more bars of every Deriv market's history, in the background
                        self.sweep_markets()
                    if tick % 30 == 15 and not getattr(self, "_releases_running", False):   # ~every minute: a US release out?
                        self._releases_running = True
                        asyncio.get_running_loop().run_in_executor(None, self._releases_bg)
                    if tick % 300 == 120 and not getattr(self, "_agents_running", False):   # ~every 10 min: Atlas's jobs due?
                        self._agents_running = True
                        asyncio.get_running_loop().run_in_executor(None, self._agents_bg)
                    if tick % 300 == 60 and not getattr(self, "_backing_up", False):   # ~every 10 min: is a backup due?
                        self._backing_up = True
                        asyncio.get_running_loop().run_in_executor(None, self._backup_bg)
                    if (tick % 10800 == 300 or kv_get(self.conn, "retrain_now") or kv_get(self.conn, "research_now")
                            or kv_get(self.conn, "autopilot_now")) and not getattr(self, "_refining", False):
                        # runs beside the loop, so prices, positions and alerts keep flowing during long research
                        self._refining = True
                        asyncio.get_running_loop().run_in_executor(None, self._refine_bg)
                except sqlite3.OperationalError as e:
                    if not self._db_busy(e):
                        traceback.print_exc()
                except Exception:
                    traceback.print_exc()
                tick += 1
                await asyncio.sleep(FEED_SECONDS)
        finally:
            await self.source.close()
