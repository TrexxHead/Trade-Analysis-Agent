"""Kora Terminal - the trading hub.

Reads SQLite (trade history from ingest; live quotes/positions/account and
Kora's analyses from the Kora service, scripts/run_kora.py) and presents
the 11 Kora screens plus the per-instrument breakdown. Kora is an analyst:
nothing in this app places, modifies or closes an order.

Run via scripts/run_dashboard.py (binds 127.0.0.1). Set DASHBOARD_PASSWORD
in .env before exposing it anywhere else.
"""
from __future__ import annotations

import calendar as calendar_module
import json
import os
import re
import secrets
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import hmac
import time

from flask import Flask, Response, flash, jsonify, redirect, render_template, request, session, url_for

from src.analyst import llm, notify
from src.analyst.config import DEFAULT_SETTINGS, by_code, get_settings, in_view, instruments, load_watchlist, watchlist_codes
from src.analyst.fundamentals import sessions
from src.analysis.metrics import breakdown_by_hour, breakdown_by_weekday, compute_period_stats
from src.dashboard import data as D
from src.store.db import (
    add_decision,
    analyses_between, get_flags, get_quotes, get_setup_stats, get_trade, get_trade_charts, get_trades, kora_connection,
    kv_get, kv_set, latest_analyses, list_decisions, list_plans, upsert_annotation,
)

ROOT = Path(__file__).resolve().parents[2]
BACKTESTS_DIR = ROOT / "backtests_out"
DASHBOARD_PASSWORD = os.environ.get("DASHBOARD_PASSWORD")
SYNC_TOKEN = os.environ.get("KORA_SYNC_TOKEN")   # shared secret the PC sync agent sends (cloud mode)

app = Flask(__name__)
app.json.sort_keys = False   # keep indicator settings in their natural order (MACD fast, slow, signal)
app.jinja_env.policies["json.dumps_kwargs"] = {"sort_keys": False}


def _secret_key() -> str:
    """Stable across restarts so sign-ins survive a dashboard restart."""
    if os.environ.get("FLASK_SECRET"):
        return os.environ["FLASK_SECRET"]
    conn = kora_connection()
    key = kv_get(conn, "flask_secret")
    if not key:
        key = secrets.token_hex(32)
        kv_set(conn, "flask_secret", key)
    return key


app.secret_key = _secret_key()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=os.environ.get("KORA_PUBLIC") == "1",   # HTTPS-only cookie on the cloud server
                  MAX_CONTENT_LENGTH=8 * 1024 * 1024,
                  PERMANENT_SESSION_LIFETIME=timedelta(days=30))
_FAILED: dict[str, list[float]] = {}

PAGES = {
    "today": ("Today", "What deserves your attention right now", "/", "sun"),
    "charts": ("Charts", "Multi-timeframe workspace", "/charts", "candlestick-chart"),
    "kora": ("Kora", "Market analyst · setups & reasoning · never trades", "/kora", "bot"),
    "agents": ("Agents", "Kora and Atlas: two independent reads of every setup, scored on outcomes", "/agents", "users"),
    "scanner": ("Scanner", "Your scan list ranked: Kora's read, momentum and setups", "/scanner", "radar"),
    "markets": ("All markets", "Every Deriv market: charts and history for all, Kora scans the list you choose", "/markets", "globe"),
    "calendar": ("Economic Calendar", "This week's releases", "/calendar", "calendar-clock"),
    "playbook": ("Playbook", "What's live, what's in training, and what's close to earning live status", "/playbook", "clipboard-check"),
    "strategies": ("Build & test", "Every strategy in one place: build, backtest, compare", "/strategies", "git-branch"),
    "research": ("Research", "What has actually worked on your instruments, out of sample", "/research", "microscope"),
    "lab": ("Paper trading", "Kora's paper account & self-refinement", "/lab", "flask-conical"),
    "governance": ("Approvals", "Evidence, approvals and why each idea is or isn't eligible", "/governance", "shield-check"),
    "backtests": ("Kora setups", "Replay Kora's built-in setups on real history", "/backtests", "history"),
    "positions": ("Positions", "Open trades & history", "/positions", "layers"),
    "risk": ("Risk", "Exposure, limits & stress", "/risk", "shield"),
    "analytics": ("Analytics", "Quant performance review", "/analytics", "bar-chart-3"),
    "journal": ("Journal", "Auto-journaled trades", "/journal", "notebook-pen"),
    "growth": ("Growth", "Kaizen: 1% better every day - your habits, Kora's lessons", "/growth", "sprout"),
    "insights": ("AI Insights", "Ask Kora anything", "/insights", "sparkles"),
    "settings": ("Settings", "Data, alerts & Kora", "/settings", "settings"),
    "data": ("Data health", "Feeds, candle coverage, incidents and records", "/data", "database"),
    "knowledge": ("Feedback", "What you've told Kora, and what's being done about it", "/knowledge", "message-square-more"),
}
# Sidebar sections. Sections listed in TABBED also get a tab strip on each of
# their pages, because those pages feed each other.
# Jan 2027: 14 sidebar entries became 10. Today is the one home page (the old Dashboard's equity curve moved to
# Analytics, its sessions and 1% focus to Today); each section's other pages are tabs on its strip.
NAV_GROUPS = [
    ("", ["today"]),
    ("Markets", ["charts", "scanner"]),
    ("Kora", ["kora"]),
    ("Strategy Lab", ["playbook", "strategies", "research"]),
    ("Portfolio", ["positions", "journal"]),
    ("", ["settings"]),
]
# Tab strips across related pages. A page listed here but not in the sidebar lives under its section's
# first sidebar page (e.g. All markets and Calendar sit under Scanner, Growth under Positions).
TAB_SETS = {
    "Markets": ["scanner", "markets", "calendar"],
    "Kora": ["kora", "insights", "agents"],
    "Strategy Lab": ["playbook", "strategies", "research", "backtests", "lab", "governance"],
    "Portfolio": ["positions", "journal", "analytics", "growth"],
    "System": ["settings", "data", "knowledge"],
}
TAB_LABELS = {"settings": "Settings", "data": "Data health", "kora": "Overview", "backtests": "Setups replay", "growth": "Growth & lessons",
              "insights": "Ask Kora", "risk": "Risk", "agents": "Atlas review", "calendar": "Calendar"}
TABBED = set(TAB_SETS)


def _parent(active: str) -> str:
    """The sidebar entry a page sits under."""
    for title, keys in TAB_SETS.items():
        if active in keys:
            side = next((k for k in keys if any(k in g for _, g in NAV_GROUPS)), keys[0])
            return active if any(active in g for _, g in NAV_GROUPS) else side
    return active
SUBPAGES = {
    "trades": ("Trades", "Full trade history"), "mistakes": ("Mistakes", "Rule violations"),
    "backtests": ("Backtests", "Replay Kora's setups on real history"), "pnl": ("P&L Calendar", "Daily P&L heatmap"),
    "report": ("Kora breakdown", "Full multi-timeframe analysis"),
}


_USAGE: dict = {"buf": {}, "flushed": 0.0}


@app.before_request
def _usage_start():
    request._t0 = time.perf_counter()


@app.after_request
def _usage_log(resp):
    """Which pages you use and how fast they load - feeds the evening report's dashboard notes."""
    try:
        ep = request.endpoint or ""
        if request.method == "GET" and resp.status_code == 200 and ep and not ep.startswith(("api", "static", "service_worker", "journal_shot")):
            b = _USAGE["buf"].setdefault(ep, [0, 0.0])
            b[0] += 1
            b[1] += (time.perf_counter() - getattr(request, "_t0", time.perf_counter())) * 1000
        if _USAGE["buf"] and time.time() - _USAGE["flushed"] > 60:
            conn = _conn()
            u = kv_get(conn, "usage", {}) or {}
            day = u.setdefault(datetime.now().astimezone().date().isoformat(), {})
            for k, (n, ms) in _USAGE["buf"].items():
                a = day.setdefault(k, [0, 0.0])
                a[0] += n
                a[1] += ms
            kv_set(conn, "usage", dict(sorted(u.items())[-21:]))
            _USAGE.update(buf={}, flushed=time.time())
    except Exception:
        pass
    return resp


_GZIP_TYPES = ("text/html", "application/json", "text/css", "application/javascript", "text/javascript",
               "image/svg+xml", "application/manifest+json")


@app.after_request
def _gzip(resp):
    """Compress pages and JSON (about 5-10x smaller: it matters on the phone over Tailscale). Skips small bodies,
    streams and anything already encoded."""
    try:
        if (resp.status_code != 200 or resp.mimetype not in _GZIP_TYPES or (resp.is_streamed and not resp.direct_passthrough)
                or "Content-Encoding" in resp.headers or "gzip" not in (request.headers.get("Accept-Encoding") or "")):
            return resp
        resp.direct_passthrough = False                  # static files arrive as a file wrapper
        body = resp.get_data()
        if len(body) < 1024:
            return resp
        import gzip
        resp.set_data(gzip.compress(body, compresslevel=6))
        resp.headers["Content-Encoding"] = "gzip"
        resp.headers["Content-Length"] = str(len(resp.get_data()))
        resp.vary.add("Accept-Encoding")
    except Exception:
        pass
    return resp


@app.before_request
def _require_login():
    """With DASHBOARD_PASSWORD set, every page needs a signed-in session."""
    if not DASHBOARD_PASSWORD or request.endpoint in ("login", "static", "api_sync", "service_worker") or session.get("auth"):
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "Signed out - reload the page and sign in."}), 401
    return redirect(url_for("login", next=request.full_path if request.query_string else request.path))


@app.route("/login", methods=["GET", "POST"])
def login():
    nxt = request.values.get("next") or "/"
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = "/"
    if not DASHBOARD_PASSWORD:
        return redirect(nxt)
    error = None
    ip = request.headers.get("CF-Connecting-IP") or request.remote_addr or "?"
    recent = [t for t in _FAILED.get(ip, []) if time.time() - t < 900]
    _FAILED[ip] = recent
    if request.method == "POST":
        if len(recent) >= 5:
            error = "Too many attempts. Try again in 15 minutes."
        elif hmac.compare_digest((request.form.get("password") or "").encode(), DASHBOARD_PASSWORD.encode()):
            session.clear()
            session.permanent = True
            session["auth"] = True
            _FAILED.pop(ip, None)
            return redirect(nxt)
        else:
            _FAILED[ip].append(time.time())
            time.sleep(1)
            error = "That password isn't right."
    return render_template("login.html", next=nxt, error=error)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


def _conn():
    return kora_connection()


app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 7 * 86400   # static files are versioned below, so cache them hard


@app.url_defaults
def _static_version(endpoint, values):
    """?v=<mtime> on every static URL: browsers cache them for a week but pick up changes at once."""
    if endpoint == "static" and "filename" in values:
        try:
            values["v"] = int(os.path.getmtime(os.path.join(app.static_folder, values["filename"])))
        except OSError:
            pass


@app.after_request
def _gzip(resp):
    """Compress HTML/JSON/JS/CSS - matters most once the hub is reached over the internet."""
    try:
        if (resp.status_code != 200 or resp.direct_passthrough or "gzip" not in (request.headers.get("Accept-Encoding") or "")
                or resp.headers.get("Content-Encoding")):
            return resp
        ctype = resp.headers.get("Content-Type", "")
        if not any(t in ctype for t in ("text/", "json", "javascript", "svg")):
            return resp
        data = resp.get_data()
        if len(data) < 1400:
            return resp
        import gzip as _gz
        resp.set_data(_gz.compress(data, compresslevel=5))
        resp.headers["Content-Encoding"] = "gzip"
        resp.headers["Content-Length"] = str(len(resp.get_data()))
        resp.headers.add("Vary", "Accept-Encoding")
    except Exception:
        pass
    return resp


def _my_strategy_names(settings: dict) -> list[dict]:
    try:
        from src.analyst import strategies as ST
        return [{"id": s["id"], "name": s["name"], "tf": s["params"].get("entry_tf", "M15")} for s in ST.saved(settings)]
    except Exception:
        return []


@app.context_processor
def _shell():
    conn = _conn()
    trades = get_trades(conn)
    feed = D.feed_status(conn)
    acct = D.account_state(conn, trades)
    settings = get_settings(conn)
    search = [{"label": m["code"], "sub": m["name"], "kind": "instrument", "href": f"/charts?code={m['code']}"} for m in instruments()]
    search += _search_pages(settings)
    last_dec = list_decisions(conn, limit=1)
    gov_banner = []          # fail-closed states that aren't about prices (those have their own banner)
    if (settings.get("governance") or {}).get("kill_switch"):
        gov_banner.append("Kill switch is ON: nothing is presented as eligible for your live account. Turn it off in Strategy Lab → Approvals.")
    try:
        from src.ops import backup as _BK
        if _BK.key_problem():
            gov_banner.append("Backups are stopped: the backup key in .env isn't valid. Run  py -3.13 scripts/backup_kora.py --check-key")
        elif (kv_get(conn, "backup_state") or {}).get("error"):
            gov_banner.append("The last backup failed: " + kv_get(conn, "backup_state")["error"][:160])
    except Exception:
        pass
    from src.store import accounts as AC
    areg = AC.registry(conn)
    return {
        "akind": lambda account_id: AC.kind(areg, account_id), "xaccts": AC.extras(conn), "afresh": AC.freshness(conn),
        "PAGES": PAGES, "SUBPAGES": SUBPAGES, "NAV_GROUPS": NAV_GROUPS, "TABBED": TABBED, "TAB_SETS": TAB_SETS,
        "TAB_LABELS": TAB_LABELS, "nav_parent": _parent, "feed": feed, "acct": acct, "D": D,
        "settings": settings, "search_index": search, "my_strategies": _my_strategy_names(settings), "n_positions": len(acct["positions"]),
        "mood": "content" if (acct["day_pl"] or 0) >= 0 else "concerned",
        "last_decision_id": last_dec[0]["id"] if last_dec else 0,
        "signed_in": bool(DASHBOARD_PASSWORD and session.get("auth")), "gov_banner": gov_banner,
    }


# =================================================================== cloud sync
SYNC_KEYS = ("account", "positions", "orders", "symbol_specs")


@app.route("/api/sync", methods=["POST"])
def api_sync():
    """The PC sync agent pushes the live MT5 account here (cloud mode).
    Auth: X-Kora-Sync-Token must equal KORA_SYNC_TOKEN. Not reachable with no token configured."""
    tok = request.headers.get("X-Kora-Sync-Token") or ""
    if not SYNC_TOKEN or not hmac.compare_digest(tok.encode(), SYNC_TOKEN.encode()):
        time.sleep(0.5)
        return jsonify({"error": "bad sync token"}), 403
    d = request.get_json(silent=True)
    if not isinstance(d, dict):
        return jsonify({"error": "expected JSON"}), 400
    conn = _conn()
    from src.store import accounts
    trades = [t for t in (d.get("trades") or []) if isinstance(t, dict)
              and all(t.get(f) is not None for f in ("id", "source", "account_id", "symbol", "direction", "open_time", "close_time", "pnl"))]
    acct = d.get("account") if isinstance(d.get("account"), dict) else {}
    where = "primary"
    if acct.get("login"):
        where = accounts.apply_snapshot(conn, acct, d.get("positions") if isinstance(d.get("positions"), list) else [],
                                        d.get("orders") if isinstance(d.get("orders"), list) else [],
                                        d.get("symbol_specs") if isinstance(d.get("symbol_specs"), dict) else None, trades, via="pc-sync")
    else:
        for k in SYNC_KEYS:
            if k in d and isinstance(d[k], (dict, list)):
                kv_set(conn, k, d[k])
        if trades:
            from src.store.db import upsert_trades
            upsert_trades(conn, trades)
    n = len(trades)
    if trades:
        kv_set(conn, "history_sync", {"at": D.utcnow().isoformat(), "trades": n, "days": d.get("days"), "via": "pc-sync"})
    if where == "extra":
        return jsonify({"ok": True, "trades": n, "stored_as": "demo"})
    if d.get("quotes") and isinstance(d["quotes"], dict):
        kv_set(conn, "broker_quotes", d["quotes"])   # broker-side prices, for comparing with the feed
    kv_set(conn, "account_sync", {"at": D.utcnow().isoformat(), "host": str(d.get("host") or "")[:60],
                                  "terminal": bool(d.get("terminal", True)), "trades": n})
    return jsonify({"ok": True, "trades": n})


@app.route("/sw.js")
def service_worker():
    """Root-scoped service worker so the hub installs as an app on phones."""
    r = app.send_static_file("sw.js")
    r.headers["Cache-Control"] = "no-cache"
    r.headers["Service-Worker-Allowed"] = "/"
    return r


# =================================================================== screens
@app.route("/playbook")
def playbook_page():
    from src.analyst import playbook as PB
    from src.analyst import research as RS
    conn = _conn()
    ents = PB.entries(conn)
    by_code: dict = {}
    for e in ents:
        by_code.setdefault(e["code"], []).append(e)
    store = kv_get(conn, "research")
    styles = {c: RS.best_by_style(store, c) for c in by_code}
    from src.analyst import autopilot as AP
    from src.analyst.config import by_code as _catalog
    settings = get_settings(conn)
    lab = {"log": kv_get(conn, AP.KEY_LOG, {}) or {}, "strats": list(reversed(kv_get(conn, AP.KEY_STRATS, []) or [])),
           "settings": settings.get("autopilot") or {}, "universe": settings.get("research_universe") or [],
           "catalog": sorted(_catalog()), "running": bool(kv_get(conn, "autopilot_now"))}
    from src.governance import incubator as INC
    view = request.args.get("view", "board")
    inc = INC.board(conn, ents) if view == "incubator" else {}
    return render_template("playbook.html", active="playbook", by_code=by_code, sug=PB.suggestions(conn, ents), PB=PB, styles=styles,
                           decided=bool((kv_get(conn, PB.KEY, {}) or {}).get("proposed_at")), lab=lab, view=view, inc=inc, INC=INC)


@app.route("/api/autopilot", methods=["POST"])
def api_autopilot():
    """Run Kora's lab now, or retire / restore one of her strategies."""
    from src.analyst import autopilot as AP
    conn = _conn()
    b = request.get_json(force=True) or {}
    if b.get("action") == "run_now":
        kv_set(conn, "autopilot_now", True)
        return jsonify({"ok": True, "message": "Kora's lab will run within a minute (if the service is running); it takes about "
                                               f"{(get_settings(conn).get('autopilot') or {}).get('budget_minutes', 12)} minutes."})
    if b.get("action") in ("retire", "restore") and b.get("id"):
        strats = kv_get(conn, AP.KEY_STRATS, []) or []
        for s in strats:
            if s["id"] == b["id"]:
                s["status"] = "retired" if b["action"] == "retire" else "training"
                s["by"] = "you"
        kv_set(conn, AP.KEY_STRATS, strats)
        return jsonify({"ok": True})
    return jsonify({"ok": False, "message": "bad request"}), 400


@app.route("/api/playbook", methods=["POST"])
def api_playbook():
    from src.analyst import playbook as PB
    conn = _conn()
    b = request.get_json(force=True) or {}
    if b.get("action") == "apply_proposal":
        return jsonify({"ok": True, "n": PB.apply_proposal(conn)})
    if b.get("status") not in PB.STATUSES or not b.get("setup") or not b.get("code"):
        return jsonify({"ok": False, "message": "bad request"}), 400
    PB.set_status(conn, b["setup"], b["code"], b["status"])
    return jsonify({"ok": True})


@app.route("/growth")
def growth_page():
    from src.analyst import growth, memory
    conn = _conn()
    trades = get_trades(conn)
    k = growth.daily(conn, trades=trades)
    now = datetime.now().astimezone()
    from src.analyst import follow as FW
    fstats = FW.stats(conn)
    return render_template("growth.html", active="growth", k=k, prof=growth.profile(conn, trades), kp=growth.kora_progress(conn),
                           sugg=FW.recent(conn, 12), fstats=fstats, fsum=FW.summary(fstats),
                           fol=growth.alert_follow_through(conn, trades), topics=growth.interests(conn), lessons=memory.lessons(conn, 6),
                           evening=(kv_get(conn, "evening_reports", []) or [])[-7:][::-1],
                           today_label=f"{now.strftime('%A')} {now.day} {now.strftime('%B')}")


def _equity_curve(conn, trades, q) -> tuple[list, str]:
    """Account equity snapshots if there are enough, else the closed-trade balance, else cumulative P&L."""
    hist = kv_get(conn, "equity_history", []) or []
    if len(hist) >= 10:
        curve = [v for _, v in hist]
        curve_label = f"Equity · {D.duration(hist[0][0])} of snapshots"
    elif trades and q.get("start_balance"):
        curve = [q["start_balance"]] + [b for _, b in D.balance_curve(trades, q["start_balance"])]
        curve_label = f"Closed-trade balance · {len(trades)} trades"
    elif trades:
        run, curve = 0.0, [0.0]
        for t in trades:
            run += t["pnl"]
            curve.append(run)
        curve_label = f"Cumulative P&L · {len(trades)} trades"
    else:
        curve, curve_label = [], ""
    return curve, curve_label


@app.route("/dashboard")
def dashboard():
    """The old Dashboard: merged into Today (Jan 2027). Kept so bookmarks still land somewhere useful."""
    return redirect("/", 301)


def _kaizen_card(conn, trades):
    from src.analyst import growth
    try:
        return growth.daily(conn, trades=trades)
    except Exception as e:
        print(f"kaizen failed: {e}", file=sys.stderr)
        return None


from src.governance.policy import SEVERITY as P_SEV  # noqa: E402  (used by the chart workspace)
from src.governance import policy as P  # noqa: E402


@app.route("/")
@app.route("/today")          # old address, kept working
def today_page():
    from src.dashboard import today as TD
    conn = _conn()
    return render_template("today.html", active="today", t=TD.build(conn), sessions=sessions(),
                           kz=_kaizen_card(conn, get_trades(conn)))


_DNA_CACHE: dict = {}


@app.route("/api/dna/<code>")
def api_dna(code):
    """Market DNA (src/analyst/dna.py): how this market behaves, from its own finished candles. Cached per hour."""
    from src.analyst import dna as DNA
    meta = by_code().get(code)
    if not meta:
        return jsonify({"error": f"Unknown market {code}"}), 404
    conn = _conn()
    hour = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H")
    hit = _DNA_CACHE.get(code)
    if hit and hit[0] == hour:
        return jsonify(hit[1])
    try:
        h1 = _chart_candles(conn, meta, "H1", 5000)
        d1 = _chart_candles(conn, meta, "D1", 750)
    except Exception as e:
        return jsonify({"error": f"No history for {code} yet: {str(e)[:160]}"}), 503
    q = (get_quotes(conn).get(meta["code"]) or {}).get("price")
    out = DNA.build(meta["code"], h1, d1, quote=q)
    if len(_DNA_CACHE) > 40:
        _DNA_CACHE.clear()
    _DNA_CACHE[code] = (hour, out)
    return jsonify(out)


@app.route("/api/since")
def api_since():
    """What changed since your last visit (the time comes from this browser). Read-only."""
    from src.dashboard import since as SN
    from src.analyst.config import watchlist_codes
    try:
        t = datetime.fromisoformat((request.args.get("t") or "").replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
    except ValueError:
        return jsonify({"error": "t must be an ISO time"}), 400
    conn = _conn()
    return jsonify(SN.digest(conn, t, codes=watchlist_codes(get_settings(conn))))


@app.route("/api/today")
def api_today():
    from src.dashboard import today as TD
    t = TD.build(_conn())
    return jsonify({"counts": t["counts"], "review_positions": t["review_positions"], "next_refresh": t["next_refresh"],
                    "health": {"state": t["health"]["state"], "problems": t["health"]["problems"]}})


@app.route("/charts")
def charts():
    rows = D.instrument_rows(_conn())
    code = (request.args.get("code") or (rows[0]["code"] if rows else "")).upper()
    tf = request.args.get("tf", "M15").upper()
    from src.analyst import library as L
    from src.analyst import strategies as ST
    settings = get_settings(_conn())
    strat_opts = [{"ref": s["id"], "name": s["name"], "tf": s["params"].get("entry_tf", "M15"), "group": "Your strategies"} for s in ST.saved(settings)]
    strat_opts += [{"ref": f"lib:{p['id']}:0", "name": p["name"], "tf": None, "group": "Library"} for p in L.PRESETS]
    return render_template("charts.html", active="charts", rows=rows, code=code, tf=tf, meta=by_code().get(code),
                           strat_opts=strat_opts, strategy=request.args.get("strategy") or "")


@app.route("/charts/mtf")
def charts_mtf():
    """K09-b: the 4H -> 1H -> 15M read, linked in time, with the market's decision beside it (a bottom sheet on phones)."""
    conn = _conn()
    rows = D.instrument_rows(conn)
    code = (request.args.get("code") or (rows[0]["code"] if rows else "")).upper()
    rep = latest_analyses(conn).get(code) or {}
    cands = rep.get("candidates") or []
    best = max(cands, key=lambda c: (P_SEV.get((c.get("decision") or {}).get("status"), 0), c.get("confidence") or 0), default=None)
    m5 = request.args.get("m5") == "1"           # S7.02: optional 5m detail under the 15m
    panes = parse_panes(request.args.get("p"), code) or [{"code": code, "tf": t} for t in ["H4", "H1", "M15"] + (["M5"] if m5 else [])]
    return render_template("charts_mtf.html", active="charts", rows=rows, code=code, meta=by_code().get(code), rep=rep, best=best,
                           tfs=[p["tf"] for p in panes], panes=panes, m5=m5, ws=workspace_facts(rep, best),
                           all_tfs=list(CHART_TF_SECONDS), tf_label=TF_LABEL,
                           linked_code=request.args.get("same") != "0" and len({p["code"] for p in panes}) == 1)


TF_LABEL = {"M1": "1M", "M5": "5M", "M15": "15M", "M30": "30M", "H1": "1H", "H4": "4H", "D1": "1D", "W1": "1W"}


def parse_panes(raw: str | None, code: str) -> list[dict]:
    """Multi-chart layout from the URL: p=XAUUSD:H4,XAUUSD:H1 (1 to 4 panes). Unknown markets or timeframes are dropped."""
    out = []
    for part in (raw or "").split(",")[:4]:
        c, _, t = part.strip().upper().partition(":")
        if not t:
            c, t = code, c
        if c in by_code() and t in CHART_TF_SECONDS:
            out.append({"code": c, "tf": t})
    return out


def _drawdown(conn) -> dict:
    """Review A27: the live account's drawdown from its flow-adjusted high (None when it can't be measured)."""
    try:
        from src.governance import drawdown as DD
        return DD.current(conn)
    except Exception:
        return {"drawdown": None, "basis": "could not be measured"}


def workspace_facts(rep: dict, cand: dict | None, now: datetime | None = None) -> dict:
    """S7.02: confirmation, expiry and distance from the trigger for the plan on screen (all hypothetical)."""
    if not cand or not rep:
        return {}
    now = now or datetime.now(timezone.utc)
    d = cand.get("decision") or {}
    codes = {r.get("code") for r in d.get("reasons") or []}
    confirmed = "CONFIRMATION_INCOMPLETE" not in codes and d.get("status") != P.WAIT_FOR_CONFIRMATION
    price, entry, stop, atr = rep.get("price"), cand.get("entry"), cand.get("stop"), rep.get("atr")
    dist = None
    if price is not None and entry is not None:
        gap = float(price) - float(entry)
        risk = abs(float(entry) - float(stop)) if stop is not None else None
        dist = {"price": round(gap, 6), "atr": round(gap / float(atr), 2) if atr else None,
                "risk": round(abs(gap) / risk, 2) if risk else None,
                "side": "at the trigger" if abs(gap) < 1e-12 else ("above" if gap > 0 else "below")}
    exp, left = d.get("expires_at"), None
    if exp:
        try:
            left = int((datetime.fromisoformat(exp) - now).total_seconds())
        except ValueError:
            left = None
    return {"trigger": cand.get("trigger"), "invalidation": cand.get("invalidation"), "confirmed": confirmed,
            "expires_at": exp, "seconds_left": left, "expired": left is not None and left <= 0, "distance": dist}


def decision_at(conn, code: str, t: datetime) -> dict | None:
    """The newest decision Kora had recorded for this market at time t, with its signal's levels."""
    try:
        r = conn.execute("SELECT d.decision_id, d.status, d.reasons_json, d.evaluated_at, d.expires_at, s.direction, s.entry, "
                         "s.stop, s.tp1, s.timeframe, s.scope FROM gov_decisions d LEFT JOIN gov_signals s ON s.signal_id = d.signal_id "
                         "WHERE d.code = ? AND d.evaluated_at <= ? ORDER BY d.evaluated_at DESC LIMIT 1",
                         (code, t.isoformat())).fetchone()
    except Exception:
        return None
    if not r:
        return None
    d = dict(r)
    d["reasons"] = [x.get("message") for x in json.loads(d.pop("reasons_json") or "[]")][:4]
    d["label"] = P.LABEL.get(d["status"], d["status"])
    d["expired_then"] = bool(d.get("expires_at") and d["expires_at"] <= t.isoformat())
    return d


@app.route("/kora")
def kora():
    conn = _conn()
    reps = D.watched_analyses(conn)
    rows = [r for r in D.instrument_rows(conn) if r["watched"]]
    code = (request.args.get("code") or "").upper()
    if code not in reps:
        code = max(reps, key=lambda c: reps[c].get("opportunity") or 0) if reps else None
    focus = reps.get(code) if code else None
    today = datetime.now(timezone.utc).date().isoformat()
    n_analyses = conn.execute("SELECT COUNT(*) FROM analyses WHERE created_at >= ?", (today,)).fetchone()[0]
    from src.analyst import strategy_watch as SW
    mywatch = sorted((kv_get(conn, SW.STATE, {}) or {}).values(), key=lambda e: (e.get("signal") is None, e["name"], e["code"]))
    myrec = {e["strategy"]: SW.record(conn, e["strategy"]) for e in mywatch}
    return render_template("kora.html", active="kora", SY=__import__("src.analyst.style", fromlist=["x"]), mywatch=mywatch, myrec=myrec,
                           focus=focus, code=code, rows=rows,
                           decisions=list_decisions(conn, 60), last_cycle=kv_get(conn, "last_cycle"),
                           n_analyses=n_analyses, n_trained=len(get_setup_stats(conn)),
                           plans=list_plans(conn, limit=40), pstats=D.plan_stats(list_plans(conn, limit=10000)),
                           control=kv_get(conn, "agent_control") or {"state": "RUNNING"})


@app.route("/kora/<code>")
def kora_report(code):
    conn = _conn()
    code = code.upper()
    rep = latest_analyses(conn).get(code)
    meta = by_code().get(code)
    if not meta:
        flash(f"Unknown instrument {code}.", "r")
        return redirect(url_for("kora"))
    stats = {k[1:]: v for k, v in get_setup_stats(conn, code).items()}
    decs = [d for d in list_decisions(conn, 200) if d["code"] == code][:12]
    return render_template("kora_report.html", active="kora", sub="report", rep=rep, meta=meta,
                           stats=stats, decisions=decs, llm_ok=llm.available(),
                           plans=list_plans(conn, code, 20), pstats=D.plan_stats(list_plans(conn, code, 10000)))


# ------------------------------------------------------------------ governance (policy P1)
def _gov_scopes(conn) -> list[str]:
    """Every scope worth showing: anything with lifecycle events, plus every playbook entry with
    forward evidence or a manual status."""
    from src.analyst import playbook as PB
    from src.governance import ledger as GL
    GL.ensure(conn)
    seen = [r[0] for r in conn.execute("SELECT DISTINCT scope FROM gov_lifecycle_events WHERE scope NOT LIKE 'policy|%'")]
    for e in PB.entries(conn):
        if e.get("decided") or (e.get("forward") or {}).get("n"):
            seen.append(f"{e['setup']}|{e['code']}")
    return list(dict.fromkeys(seen))


@app.route("/governance")
def governance_page():
    from src.analyst import playbook as PB
    from src.governance import ledger as GL
    from src.governance import lifecycle as LC
    from src.governance import policy as GP
    from src.ops import health as HL
    conn = _conn()
    names = {f"{e['setup']}|{e['code']}": e["name"] for e in PB.entries(conn)}
    order = {GP.APPROVED: 0, GP.QUALIFIED: 1, GP.QUARANTINED: 2, GP.SHADOW: 3, GP.DISCOVERED: 4,
             GP.HISTORICAL_VALIDATION: 4, GP.RETIRED: 5}
    rows = LC.board(conn, _gov_scopes(conn))
    for r in rows:
        r["setup"], r["code"] = LC.split(r["scope"])
        r["name"] = names.get(r["scope"]) or r["setup"]
    rows.sort(key=lambda r: (order.get(r["state"], 9), -(r["evidence"]["n"] or 0), r["scope"]))
    decs = GL.decisions(conn, limit=60)
    counts: dict = {}
    for d in decs:
        counts[d["status"]] = counts.get(d["status"], 0) + 1
    _st = get_settings(conn)
    gov_settings = _st.get("governance") or {}
    _nt = _st.get("notify") or {}
    limits = {"day": int(GP.setting({"max_reviews_day": gov_settings.get("max_reviews_day", _nt.get("max_setups_day", 4))}, "max_reviews_day")),
              "cool": int(GP.setting({"cooldown_h": gov_settings.get("cooldown_h", _nt.get("cooldown_hours", 6))}, "cooldown_h"))}
    rows = [r for r in rows if not r["scope"].startswith("policy|")]
    from src.governance import pause as PZ
    return render_template("governance.html", active="governance", rows=rows, decs=decs, counts=counts, GP=GP,
                           gov_settings=gov_settings, limits=limits, pauses=PZ.active(conn), pause_hist=PZ.history(conn, 12),
                           drawdown=_drawdown(conn),
                           PZ=PZ, held=(kv_get(conn, "alerts_held", []) or [])[-5:][::-1],
                           health=HL.health(conn), events=GL.events(conn, limit=40))


@app.route("/api/pause", methods=["POST"])
def api_pause():
    """S1.09: pause / resume new setup alerts (global, one market 'code:XAUUSD', or one setup scope). JSON only, with a
    reason; an emergency pause can only be lifted here, with a reason of 10+ characters. Position warnings never pause."""
    from src.governance import pause as PZ
    if not request.is_json:
        return jsonify({"ok": False, "message": "JSON required"}), 415
    b = request.get_json() or {}
    scope = (b.get("scope") or PZ.GLOBAL).strip() or PZ.GLOBAL
    why = (b.get("reason") or "").strip()
    try:
        if b.get("action") == "pause":
            PZ.pause(_conn(), scope, why, actor="user", kind="emergency" if b.get("kind") == "emergency" else "manual")
        elif b.get("action") == "resume":
            PZ.resume(_conn(), scope, why, actor="user")
        else:
            return jsonify({"ok": False, "message": "unknown action"}), 400
    except PZ.PauseError as e:
        return jsonify({"ok": False, "message": str(e)}), 409
    return jsonify({"ok": True, "active": PZ.active(_conn())})


@app.route("/data")
def data_page():
    """K06 + K03: where Kora's data comes from and how good it is - feed, candle coverage and quality per market and
    timeframe, incidents, spread observations, rule versions and your trades matched to signals. Read-only."""
    from src.governance import registry as RG
    from src.ingest import quality as Q
    from src.ops import health as HL
    conn = _conn()
    from src.ingest import sessions as SS
    hours = kv_get(conn, SS.KEY, {}) or {}
    cov = Q.coverage({m["code"]: m for m in instruments()}, hours=hours)
    codes = sorted({r["code"] for r in cov} | set(watchlist_codes(get_settings(conn))))
    spreads = {c: RG.spread_summary(conn, c) for c in codes}
    ex, ex_inv = _execution(conn)
    return render_template("data.html", active="data", health=HL.health(conn), cov=cov, incidents=RG.incidents(conn, limit=60),
                           spreads={c: s for c, s in spreads.items() if s.get("n")}, versions=RG.versions(conn, limit=60),
                           links=RG.plan_vs_actual(conn, 40), insts=RG.instruments(conn), up=_uptime(conn),
                           markets=_markets_now(conn, hours), ex=ex, ex_inv=ex_inv, reviews=_reviews(conn))


def _reviews(conn) -> dict:
    from src.ops import reviews as RVW
    try:
        return {"rows": RVW.summary(conn), "unconfigured": RVW.NOT_CONFIGURED}
    except Exception as e:
        return {"rows": [], "unconfigured": RVW.NOT_CONFIGURED, "error": str(e)}


def _execution(conn):
    """S3.08: execution quality report (read-only), or an explicit empty state."""
    from src.governance import execution as EX
    try:
        return EX.report(conn), EX.investigations(conn, open_only=True)
    except Exception as e:
        return {"legs": 0, "days": 90, "source": "your read-only MT5 deal history", "segments": [],
                "empty_reason": f"Execution report unavailable: {e}"}, []


def _markets_now(conn, hours: dict) -> list[dict]:
    """One row per market: learned hours, open or closed right now, quote age and Kora's latest data verdict."""
    from src.ingest import sessions as SS
    now = datetime.now(timezone.utc)
    quotes = get_quotes(conn)
    errs = (kv_get(conn, "heartbeat") or {}).get("errors") or {}
    reps = latest_analyses(conn)
    out = []
    from src.analyst.config import in_view
    for m in in_view(get_settings(conn), quoted=quotes):
        code, h = m["code"], hours.get(m["code"])
        q = quotes.get(code) or {}
        try:
            age = (now - datetime.fromisoformat(q["updated_at"])).total_seconds() if q.get("updated_at") else None
        except ValueError:
            age = None
        d = (reps.get(code) or {}).get("decision") or {}
        data_r = [r for r in d.get("reasons") or [] if r["code"].startswith("DATA_") or r["code"] == "MARKET_CLOSED"]
        is_open = SS.market_open(code, m.get("kind", ""), now, hours)
        out.append({"code": code, "kind": m.get("kind"), "hours": SS.summary(h), "learned": bool(h),
                    "open": is_open, "reopens": None if is_open else SS.reopens(code, now, hours),
                    "quote_age_s": age, "error": errs.get(code), "status": d.get("label"), "tone": d.get("tone"),
                    "why": "; ".join(r["message"] for r in data_r)})
    wl = watchlist_codes(get_settings(conn))
    out.sort(key=lambda r: (r["code"] not in wl, wl.index(r["code"]) if r["code"] in wl else 0))
    return out


def _uptime(conn):
    from src.ops import uptime as UP
    try:
        return UP.baseline(conn)
    except Exception as e:
        return {"days": 0, "enough": False, "verdict": f"Couldn't compute uptime ({e})."}


# ------------------------------------------------------------------ agents: Kora + Atlas
@app.route("/agents")
def agents_page():
    """Atlas, the independent reviewer: status, spend, scorecard, side-by-side reviews, notes. Read-mostly."""
    from src.agents import atlas as AT
    from src.agents import budget as BU
    from src.agents import ledger as AL
    from src.agents import orchestrator as OR
    from src.agents import scorecard as SC
    from src.agents.providers import atlas_model, key_present
    from src.agents.schema import DIMENSIONS
    conn = _conn()
    s = get_settings(conn)
    c = OR.cfg(s)
    st = AT.state(conn)
    paused = AT.paused(conn)
    status = ("off" if not c["enabled"] else "no_key" if not key_present() else "paused" if paused else
              "ready" if st.get("last_ok_at") else "waiting")
    try:
        from src.analyst import autopilot as AP
        labs = AP.active(conn)
    except Exception:
        labs = []
    from src.agents import evaluation as EV
    ev = EV.metrics(conn)
    done = {r[0] for r in conn.execute("SELECT DISTINCT review_id FROM agent_adjudications")}
    to_judge = [dict(r) for r in conn.execute("SELECT review_id, at, code, setup, selection FROM agent_reviews "
                                               "WHERE atlas_available = 1 ORDER BY at DESC LIMIT 60") if r[0] not in done][:6]
    return render_template("agents.html", active="agents", cfg=c, status=status, paused=paused, st=st, model=atlas_model(s),
                           ev=ev, to_judge=to_judge, causes=EV.causes(conn, 8), CAUSES=EV.CAUSES,
                           use={**BU.usage(conn), **BU.caps(s)}, sc=SC.scorecard(conn), reviews=AL.reviews(conn, 25),
                           daily=AL.notes(conn, "daily", 7), weekly=AL.notes(conn, "weekly", 4),
                           research=AL.notes(conn, "research", 10), modes=AL.notes(conn, "mode", 10), runs=AL.runs(conn, 20),
                           labs=labs, DIMS=DIMENSIONS)


@app.route("/agents/judge/<review_id>")
def agents_judge(review_id):
    """S6.03: blind adjudication of one review. Two anonymous reviews in a shuffled order; no names, no outcome."""
    from src.agents import evaluation as EV
    conn = _conn()
    try:
        case = EV.blind_case(conn, review_id, "you")
    except EV.EvaluationError as e:
        return render_template("agents_judge.html", active="agents", case=None, error=str(e), CLASSES=EV.ERROR_CLASSES)
    return render_template("agents_judge.html", active="agents", case=case, error=None, CLASSES=EV.ERROR_CLASSES)


@app.route("/api/atlas/adjudicate", methods=["POST"])
def api_atlas_adjudicate():
    from src.agents import evaluation as EV
    if not request.is_json:
        return jsonify({"ok": False, "message": "JSON required"}), 415
    b = request.get_json() or {}
    try:
        out = EV.adjudicate(_conn(), str(b.get("review_id") or ""), "you", b.get("findings") or [],
                            saw_outcome=bool(b.get("saw_outcome")), unresolved=bool(b.get("unresolved")),
                            note=str(b.get("note") or ""))
    except EV.EvaluationError as e:
        return jsonify({"ok": False, "message": str(e)}), 400
    return jsonify({"ok": True, "adj_id": out["adj_id"], "n": len(out["findings"])})


@app.route("/api/atlas/evaluation")
def api_atlas_evaluation():
    from src.agents import evaluation as EV
    by = request.args.get("by")
    return jsonify(EV.metrics(_conn(), segment_by=by if by in ("setup", "code", "selection", "decision_status") else None))


@app.route("/api/atlas/mode", methods=["POST"])
def api_atlas_mode():
    """Shadow <-> veto. Your decision only, with a reason, kept in the agent ledger. Veto can only downgrade."""
    from src.agents import ledger as AL
    from src.agents import scorecard as SC
    if not request.is_json:
        return jsonify({"ok": False, "message": "JSON required"}), 415
    b = request.get_json() or {}
    mode, why = b.get("mode"), str(b.get("reason") or "").strip()
    if mode not in ("shadow", "veto"):
        return jsonify({"ok": False, "message": "mode must be shadow or veto"}), 400
    if len(why) < 10:
        return jsonify({"ok": False, "message": "Give a reason (at least 10 characters): it's kept with the change."}), 400
    conn = _conn()
    cur = kv_get(conn, "settings", {}) or {}
    at = {**DEFAULT_SETTINGS["atlas"], **(cur.get("atlas") or {})}
    old = at.get("mode", "shadow")
    at["mode"] = mode
    cur["atlas"] = at
    kv_set(conn, "settings", cur)
    sc = SC.scorecard(conn)
    AL.record_note(conn, "mode", {"from": old, "to": mode, "reason": why[:500], "scorecard": sc["verdict"]}, subject="atlas_mode")
    return jsonify({"ok": True, "mode": mode, "enough_evidence": sc["enough"], "scorecard": sc["verdict"]})


@app.route("/api/atlas/required", methods=["POST"])
def api_atlas_required():
    """S1.05: require an independent review before anything is eligible (on), or not (off). With it on, a missing,
    failed, timed-out or expired review makes a setup watch-only. Your decision, with a reason, kept in the ledger."""
    from src.agents import ledger as AL
    if not request.is_json:
        return jsonify({"ok": False, "message": "JSON required"}), 415
    b = request.get_json() or {}
    why = str(b.get("reason") or "").strip()
    if len(why) < 10:
        return jsonify({"ok": False, "message": "Give a reason (at least 10 characters): it's kept with the change."}), 400
    conn = _conn()
    cur = kv_get(conn, "settings", {}) or {}
    at = {**DEFAULT_SETTINGS["atlas"], **(cur.get("atlas") or {})}
    old, at["required"] = bool(at.get("required")), bool(b.get("required"))
    cur["atlas"] = at
    kv_set(conn, "settings", cur)
    AL.record_note(conn, "required", {"from": old, "to": at["required"], "reason": why[:500]}, subject="atlas_required")
    return jsonify({"ok": True, "required": at["required"]})


@app.route("/api/atlas/test", methods=["POST"])
def api_atlas_test():
    from src.agents import atlas as AT
    conn = _conn()
    return jsonify(AT.test(conn, get_settings(conn)))


@app.route("/api/atlas/critique", methods=["POST"])
def api_atlas_critique():
    """On demand: Atlas critiques one of Kora's lab strategies."""
    from src.agents import orchestrator as OR
    from src.analyst import autopilot as AP
    if not request.is_json:
        return jsonify({"ok": False, "message": "JSON required"}), 415
    conn = _conn()
    lab = next((x for x in AP.active(conn) if x.get("id") == (request.get_json() or {}).get("lab_id")), None)
    if not lab:
        return jsonify({"ok": False, "message": "That lab strategy isn't active."}), 404
    out = OR.critique(conn, get_settings(conn), f"lab:{lab['id']}", OR.lab_facts(lab))
    return jsonify({**out, "ok": out["ok"], "message": out.get("error") or out.get("headline")})


@app.route("/api/atlas/experiment", methods=["POST"])
def api_atlas_experiment():
    """Turn one of Atlas's proposed experiments into an entry in the experiment registry (Research page)."""
    from src.agents import ledger as AL
    from src.governance import experiments as EX
    if not request.is_json:
        return jsonify({"ok": False, "message": "JSON required"}), 415
    b = request.get_json() or {}
    conn = _conn()
    AL.ensure(conn)
    r = conn.execute("SELECT payload_json FROM agent_notes WHERE note_id = ?", (str(b.get("note_id")),)).fetchone()
    try:
        ex = (json.loads(r[0]).get("experiments") or [])[int(b.get("index", -1))] if r else None
    except (ValueError, IndexError, TypeError):
        ex = None
    if not ex:
        return jsonify({"ok": False, "message": "No such proposal"}), 404
    code = (ex.get("market") or "").upper()
    rid = EX.open_manual(conn, "atlas", f"{b['note_id']}#{b['index']}", f"{ex['hypothesis']} | test: {ex.get('test') or '-'}",
                         code if code in by_code() else None)
    from src.governance import authorship as AU     # S1.02: Atlas originated it, so Atlas can't be its reviewer
    AU.record(conn, rid, "atlas", note="proposed by Atlas in " + str(b.get("note_id")))
    return jsonify({"ok": True, "experiment_id": rid})


# ------------------------------------------------------------------ feedback (K05)
@app.route("/api/feedback", methods=["POST"])
def api_feedback():
    """Capture one piece of feedback. JSON only; idempotent on capture_id, so a double tap is one record."""
    from src.feedback import store as FB
    if not request.is_json:
        return jsonify({"ok": False, "message": "JSON required"}), 415
    b = request.get_json() or {}
    cid = b.get("capture_id")
    if cid and not re.fullmatch(r"fb_[0-9a-f]{12}", str(cid)):
        return jsonify({"ok": False, "message": "bad capture id"}), 400
    try:
        item = FB.capture(_conn(), b.get("category") or "", b.get("note") or "", origin="hub",
                          target_kind=b.get("target_kind") or "general", target_id=(str(b["target_id"])[:120] if b.get("target_id") else None),
                          code=(str(b["code"])[:20] if b.get("code") else None),
                          signal_id=(str(b["signal_id"])[:64] if b.get("signal_id") else None),
                          page=(str(b["page"])[:120] if b.get("page") else None), capture_id=cid,
                          rating=b.get("rating"), severity=b.get("severity"))
    except FB.FeedbackError as e:
        return jsonify({"ok": False, "message": str(e)}), 400
    return jsonify({"ok": True, "capture_id": item["capture_id"]})


@app.route("/api/feedback/<cid>", methods=["POST"])
def api_feedback_revise(cid):
    """Triage: change status / severity / category / linked experiment. Each change is a revision with your reason."""
    from src.feedback import store as FB
    if not request.is_json:
        return jsonify({"ok": False, "message": "JSON required"}), 415
    b = request.get_json() or {}
    changes = {k: (b[k] or None) for k in FB.MUTABLE if k in b}
    conn = _conn()
    try:
        item = FB.revise(conn, cid, changes, why=(b.get("why") or "").strip(), actor="you", origin="hub")
    except FB.FeedbackError as e:
        return jsonify({"ok": False, "message": str(e)}), 400
    if item.get("status") in ("done", "rejected") and str(item.get("experiment_id") or "").startswith("EXP-"):
        from src.governance import experiments as EX      # K11-c: the experiment's closure is logged with the reason
        EX.close_manual(conn, item["experiment_id"], item["status"], (b.get("why") or "").strip())
    return jsonify({"ok": True, "item": item})


@app.route("/api/feedback/<cid>/experiment", methods=["POST"])
def api_feedback_experiment(cid):
    """K11-c: turn a triaged feedback item into an experiment ID in the registry. Testing still goes through research
    or the lab like any other idea; this only records that the question is being tested and where."""
    from src.feedback import store as FB
    from src.governance import experiments as EX
    if not request.is_json:
        return jsonify({"ok": False, "message": "JSON required"}), 415
    conn = _conn()
    item = next((i for i in FB.items(conn, limit=10000) if i["capture_id"] == cid), None)
    if not item:
        return jsonify({"ok": False, "message": "no such feedback item"}), 404
    if item["status"] == "new":
        return jsonify({"ok": False, "message": "triage it first (set a status other than New)"}), 409
    rid = EX.open_manual(conn, "feedback", cid, item.get("note") or item.get("category") or "", item.get("code"))
    why = (request.get_json() or {}).get("why") or "opened an experiment for it"
    item = FB.revise(conn, cid, {"experiment_id": rid, "status": "testing"}, why=why, actor="you", origin="hub")
    return jsonify({"ok": True, "experiment_id": rid, "item": item})


@app.route("/api/feedback/conflict/<int:inbox_id>", methods=["POST"])
def api_feedback_conflict(inbox_id):
    """Settle a hub-vs-mirror conflict: keep the hub's version (re-sent to the mirror) or take the mirror's."""
    from src.feedback import outbox
    from src.feedback import store as FB
    if not request.is_json:
        return jsonify({"ok": False, "message": "JSON required"}), 415
    keep = (request.get_json() or {}).get("keep")
    conn = _conn()
    row = conn.execute("SELECT * FROM fb_inbox WHERE id = ? AND result = 'conflict'", (inbox_id,)).fetchone()
    if not row or keep not in ("hub", "mirror"):
        return jsonify({"ok": False, "message": "no such open conflict"}), 400
    payload = json.loads(row["payload_json"] or "{}")
    if keep == "mirror":
        from src.feedback.inbound import EDITABLE, _norm
        ch = {f: _norm(f, payload[f]) for f in EDITABLE if f in payload and _norm(f, payload[f]) != "__bad__"}
        FB.revise(conn, row["capture_id"], ch, why=f"conflict settled: kept the {row['source']} version", actor="you", origin="hub")
    else:
        outbox.enqueue_item(conn, FB.get(conn, row["capture_id"]), "conflict-keep-hub")
    conn.execute("UPDATE fb_inbox SET result = ? WHERE id = ?", (f"resolved_{keep}", inbox_id))
    conn.commit()
    return jsonify({"ok": True})


@app.route("/knowledge")
def knowledge_page():
    from src.feedback import inbound, outbox
    from src.feedback import store as FB
    conn = _conn()
    st, cat, code = request.args.get("status") or None, request.args.get("category") or None, request.args.get("code") or None
    rows = FB.items(conn, st, cat, code, limit=200)
    from src.governance import ledger as GL
    from src.governance import policy as GP
    from src.agents import ledger as AGL
    for r in rows:
        r["revisions"] = FB.revisions(conn, r["capture_id"])
        r["current_note"] = FB.current_note(conn, r)
        d = None
        if r.get("decision_id"):         # S7.05: the exact decision the note is about, when it was linked
            row = conn.execute("SELECT * FROM gov_decisions WHERE decision_id = ?", (r["decision_id"],)).fetchone()
            d = dict(row) if row else None
        if d is None and r.get("signal_id"):
            d = GL.latest_decision(conn, r["signal_id"], r.get("code") or "")
        if d:
            d["reasons"] = json.loads(d.pop("reasons_json") or "[]")
            d["tone"] = GP.TONE.get(d["status"], "m")
        r["decision"] = d
        sid = r.get("signal_id") or (d or {}).get("signal_id")
        rv = AGL.review_for(conn, sid) if sid else None
        r["critique"] = ({"verdict": (rv.get("atlas") or {}).get("verdict"), "summary": (rv.get("atlas") or {}).get("summary"),
                          "available": bool(rv.get("atlas_available")), "review_id": rv.get("review_id")} if rv else None)
    return render_template("knowledge.html", active="knowledge", rows=rows, counts=FB.counts(conn), FB=FB,
                           f={"status": st, "category": cat, "code": code}, sync=outbox.health(conn),
                           conflicts=inbound.conflicts(conn))


@app.route("/api/governance", methods=["POST"])
def api_governance():
    """Your decisions about one setup on one market. Every action is recorded (append-only) with your reason.
    Approval is only possible for a QUALIFIED scope whose evidence still passes - Kora can't approve anything."""
    from src.governance import lifecycle as LC
    if not request.is_json:      # JSON only: a cross-site form post can't send this without a CORS preflight
        return jsonify({"ok": False, "message": "JSON required"}), 415
    conn = _conn()
    b = request.get_json() or {}
    scope, action, why = (b.get("scope") or "").strip(), b.get("action"), (b.get("reason") or "").strip()
    if len(why) < 4:
        return jsonify({"ok": False, "message": "Write a short reason - it's kept in the audit trail."}), 400
    if action == "policy":
        # your own limits: kill switch, the optional cooldown after a losing live trade and the optional drawdown
        # pause. Logged, append-only.
        from src.governance import ledger as GL
        cur = kv_get(conn, "settings", {}) or {}
        gov = cur.setdefault("governance", {})
        changes = {}
        if "kill_switch" in b:
            gov["kill_switch"] = changes["kill_switch"] = bool(b["kill_switch"])
        if "loss_cooldown_h" in b:
            try:
                gov["loss_cooldown_h"] = changes["loss_cooldown_h"] = max(0.0, min(72.0, float(b["loss_cooldown_h"])))
            except (TypeError, ValueError):
                return jsonify({"ok": False, "message": "cooldown must be a number of hours"}), 400
        if "drawdown_pause_pct" in b:
            try:
                gov["drawdown_pause_pct"] = changes["drawdown_pause_pct"] = max(0.0, min(50.0, float(b["drawdown_pause_pct"])))
            except (TypeError, ValueError):
                return jsonify({"ok": False, "message": "the drawdown limit must be a percentage"}), 400
        if not changes:
            return jsonify({"ok": False, "message": "nothing to change"}), 400
        kv_set(conn, "settings", cur)
        GL.add_event(conn, "policy|*", "policy", "user", why, evidence=changes)
        return jsonify({"ok": True, **changes})
    if "|" not in scope or not action:
        return jsonify({"ok": False, "message": "bad request"}), 400
    try:
        if action == "approve":
            LC.approve(conn, scope, why, days=int(b.get("days") or 90), actor="user")
        elif action == "revoke":
            LC.revoke(conn, scope, why, actor="user")
        elif action == "quarantine":
            LC.quarantine(conn, scope, why, actor="user")
        elif action == "retire":
            LC.retire(conn, scope, why, actor="user")
        elif action == "reinstate":
            LC.transition(conn, scope, "SHADOW", "user", why)
        elif action == "exception":
            LC.grant_exception(conn, scope, why, days=int(b.get("days") or 14), actor="user")
        elif action == "end_exception":
            LC.revoke_exception(conn, scope, why)
        else:
            return jsonify({"ok": False, "message": "unknown action"}), 400
    except (ValueError, PermissionError) as e:
        return jsonify({"ok": False, "message": str(e)}), 409
    return jsonify({"ok": True, "state": LC.state(conn, scope)["state"]})


@app.route("/api/decisions")
def api_decisions():
    from src.governance import ledger as GL
    conn = _conn()
    lim = max(1, min(int(request.args.get("limit", 100)), 1000))
    return jsonify({"decisions": GL.decisions(conn, code=request.args.get("code"), status=request.args.get("status"), limit=lim)})


@app.route("/healthz")
def healthz():
    """Machine-readable health. 200 when ok, 503 when degraded or down. No account data."""
    from src.ops import health as HL
    h = HL.health(_conn())
    bk = h.get("backup") or {}
    h["backup"] = {k: bk.get(k) for k in ("age_h", "verified_at", "count", "encrypted", "total_mb", "error", "key_problem") if k in bk}
    return jsonify(h), (200 if h["state"] == "ok" else 503)


@app.route("/lab")
def lab():
    from src.analyst import paper
    from src.analyst.config import watchlist_codes
    from src.analyst.setups import SETUP_NAMES
    conn = _conn()
    acct = paper.account(conn)
    allp = paper.trades(conn, limit=100000)
    base = [t for t in allp if t["policy"] == "tp1"]
    done = sorted([t for t in base if t["status"] in ("won", "lost", "breakeven", "expired")], key=lambda t: t["closed_at"])
    curve, bal = [acct["start"]], acct["start"]
    for t in done:
        bal += t["pnl"] or 0
        curve.append(bal)
    rs = [t["r"] for t in done if t["r"] is not None]
    stats = {"n": len(done), "win_rate": sum(1 for r in rs if r > 0) / len(rs) * 100 if rs else None,
             "expectancy": sum(rs) / len(rs) if rs else None, "ret": (acct["balance"] / acct["start"] - 1) * 100 if acct["start"] else None,
             "open": sum(1 for t in base if t["status"] == "open"), "pending": sum(1 for t in base if t["status"] == "pending"),
             "cancelled": sum(1 for t in base if t["status"] == "cancelled")}
    # backtest vs Kora forward vs paper vs you, per instrument + setup
    bt: dict = {}
    for (code, setup, _d), r in get_setup_stats(conn).items():
        e = bt.setdefault((code, setup), [0, 0.0])
        e[0] += r["n"]
        e[1] += r["expectancy"] * r["n"]
    fwd: dict = {}
    for p in list_plans(conn, limit=100000):
        if p["status"] in ("won", "lost", "expired") and p["result_r"] is not None:
            fwd.setdefault((p["code"], p["setup"]), []).append(p["result_r"])
    pap: dict = {}
    for t in done:
        pap.setdefault((t["code"], t["setup"]), []).append(t["r"] or 0)
    from src.analyst import strategies as ST
    all_names = dict(SETUP_NAMES)
    for st in ST.saved(get_settings(conn)):
        all_names[f"my:{st['id']}"] = f"{st['name']} (yours)"
    name_to_id = {v.lower(): k for k, v in all_names.items()}
    name_to_id.update({st["name"].lower(): f"my:{st['id']}" for st in ST.saved(get_settings(conn))})
    s2c = D.symbol_to_code()
    mine: dict = {}
    for t in get_trades(conn):
        sid = name_to_id.get((t.get("setup") or "").lower())
        if sid and s2c.get(t["symbol"]):
            mine.setdefault((s2c[t["symbol"]], sid), []).append(t["pnl"] / t["risk_amount"] if t.get("risk_amount") else None)
    edge = []
    for code in watchlist_codes(get_settings(conn)):
        for sid, sname in all_names.items():
            k = (code, sid)
            if not any(k in m for m in (bt, fwd, pap, mine)):
                continue
            my = mine.get(k, [])
            my_r = [x for x in my if x is not None]
            edge.append({"code": code, "setup": sname, "sid": sid,
                         "bt": (bt[k][1] / bt[k][0], bt[k][0]) if k in bt and bt[k][0] else None,
                         "fwd": (sum(fwd[k]) / len(fwd[k]), len(fwd[k])) if k in fwd else None,
                         "paper": (sum(pap[k]) / len(pap[k]), len(pap[k])) if k in pap else None,
                         "mine": (sum(my_r) / len(my_r) if my_r else None, len(my)) if my else None})
    log = [d for d in list_decisions(conn, 300) if d["action"].split(" ")[0] in ("RETRAIN", "AUTO-TUNE", "INSIGHT", "PAPER", "TRAIN")][:25]
    return render_template("lab.html", active="lab", pacct=acct, stats=stats, curve=D.svg_path(curve),
                           open_trades=[t for t in allp if t["status"] in ("open", "pending")][:60],
                           closed=[t for t in allp if t["status"] not in ("open", "pending")][:60],
                           policies=paper.policy_stats(conn), practice_note=paper.PRACTICE_NOTE, edge=edge, log=log,
                           best=kv_get(conn, "best_policy"), auto_off=kv_get(conn, "auto_disabled", {}) or {},
                           trained_at=kv_get(conn, "trained_at"), trained_engine=kv_get(conn, "trained_engine"),
                           policy_names=paper.POLICIES)


@app.route("/api/lab", methods=["POST"])
def api_lab():
    from src.analyst import paper
    conn = _conn()
    body = request.get_json(force=True) or {}
    if body.get("action") == "reset":
        start = max(10.0, min(10_000_000.0, float(body.get("start") or 1000)))
        paper.reset(conn, start)
        add_decision(conn, f"PAPER — account reset to ${start:,.2f}", "b", "Operator reset Kora's paper account from the Lab.")
        return jsonify({"ok": True, "message": f"Paper account reset to ${start:,.2f}"})
    if body.get("action") == "retrain":
        kv_set(conn, "retrain_now", True)
        return jsonify({"ok": True, "message": "Retraining queued - the Kora service picks it up within a minute."})
    return jsonify({"ok": False, "message": "Unknown action"}), 400


@app.route("/strategies")
def strategies_page():
    from src.analyst import indicators as IND
    from src.analyst import library as L
    from src.analyst import research as RS
    from src.analyst import rules as R
    from src.analyst import strategies as ST
    from src.analyst.config import watchlist_codes
    from src.analyst.setups import SETUP_NAMES
    conn = _conn()
    settings = get_settings(conn)
    reps = D.watched_analyses(conn)
    strats = ST.saved(settings)
    wl = watchlist_codes(settings)
    rows = []
    for code in wl:
        act = ST.active_for(settings, code)
        rows.append({"code": code, "mode": ST.mode_for(settings, code), "active": act["id"] if act else "",
                     "state": (reps.get(code) or {}).get("strategy")})
    store = kv_get(conn, "strategy_bt", {}) or {}
    research = kv_get(conn, "research") or {}
    passed = {}
    for code, d in (research.get("instruments") or {}).items():
        for r in d.get("rows", []):
            if r.get("promoted"):
                passed.setdefault(r["preset"], []).append(f"{code} {r['tf']}")
    lib = [{"id": p["id"], "name": p["name"], "family": p["family"], "evidence": p["evidence"], "variants": len(p["variants"]),
            "passed": passed.get(p["id"], [])} for p in L.PRESETS]
    mine = [{"id": s["id"], "name": s["name"], "template": s["template"], "instruments": s.get("instruments") or [],
             "params": s["params"], "notes": s.get("notes", ""), "passed": passed.get("my:" + s["id"], []),
             "rules": ST.to_rules(s) if s["template"] == "ema_stoch" else None} for s in strats]
    boot = {"mine": mine, "library": lib, "kora": [{"id": k, "name": v} for k, v in SETUP_NAMES.items()],
            "catalog": IND.catalog(), "exits": R.EXITS, "ops": R.OPS, "watchlist": wl,
            "codes": [m["code"] for m in instruments(include_disabled=True)],
            "stored": {sid: {c: {"ran_at": bt.get("ran_at"), "best": bt.get("best")} for c, bt in d.items()} for sid, d in store.items()},
            "ema_exits": ST.EXITS, "templates": ST.TEMPLATES,
            "smc": {"schema": __import__("src.analyst.smc", fromlist=["x"]).SCHEMA, "models": __import__("src.analyst.smc", fromlist=["x"]).MODELS,
                    "exits": __import__("src.analyst.smc", fromlist=["x"]).EXITS, "defaults": __import__("src.analyst.smc", fromlist=["x"]).DEFAULTS}}
    return render_template("strategies.html", active="strategies", rows=rows, strategies=strats, boot=boot)


_RESEARCH_JOB = {"running": False, "progress": "", "error": None}


@app.route("/research")
def research_page():
    from src.analyst import library as L
    from src.analyst import research as RS
    conn = _conn()
    store = kv_get(conn, "research") or {}
    insts = []
    for code, d in (store.get("instruments") or {}).items():
        insts.append({"code": code, **d, "evidence": RS.evidence_for(code),
                      "passed": [r for r in d.get("rows", []) if r.get("promoted")]})
    from src.analyst import context_model as CM
    from src.governance import experiments as EX
    try:
        exp = {"totals": EX.totals(conn), "runs": [r for r in EX.runs(conn, 30) if r["kind"] in ("lab", "research")][:12],
               "manual": EX.manual(conn), "sources": EX.sources(conn), "SST": EX.SOURCE_STATUSES}
    except Exception:
        exp = {"totals": {}, "runs": [], "manual": [], "sources": [], "SST": {}}
    regime = kv_get(conn, "regime_report") or {}
    model = CM.load(conn) or {}
    calib = (model.get("global") or model).get("calibration") if model else None
    imp = (model.get("global") or model).get("importance") if model else None
    try:
        from src.governance import protect as PR
        frozen = PR.candidates_view(conn)
    except Exception:
        frozen = []
    return render_template("research.html", active="research", store=store, insts=insts, job=_RESEARCH_JOB,
                           method=RS, n_presets=len(L.PRESETS), live=get_settings(conn).get("research_live", True),
                           exp=exp, regime=regime, calib=calib, imp=imp, frozen=frozen)


@app.route("/api/sources", methods=["POST"])
def api_sources_add():
    """K12-a: record an outside idea as an untrusted, testable claim. It can't promote, approve or alert anything."""
    from src.governance import experiments as EX
    if not request.is_json:
        return jsonify({"ok": False, "message": "JSON required"}), 415
    b = request.get_json() or {}
    try:
        sid = EX.add_source(_conn(), b.get("url"), b.get("hypothesis"), b.get("author"), b.get("published"), b.get("title"), b.get("market"))
    except ValueError as e:
        return jsonify({"ok": False, "message": str(e)}), 400
    return jsonify({"ok": True, "id": sid})


@app.route("/api/sources/<int:sid>", methods=["POST"])
def api_sources_update(sid):
    from src.governance import experiments as EX
    if not request.is_json:
        return jsonify({"ok": False, "message": "JSON required"}), 415
    b = request.get_json() or {}
    conn = _conn()
    try:
        if b.get("action") == "experiment":
            return jsonify({"ok": True, "experiment_id": EX.source_experiment(conn, sid)})
        EX.set_source_status(conn, sid, b.get("status"), (b.get("note") or "").strip())
    except ValueError as e:
        return jsonify({"ok": False, "message": str(e)}), 400
    return jsonify({"ok": True})


@app.route("/api/research", methods=["GET", "POST"])
def api_research():
    import threading
    if request.method == "GET":
        return jsonify(_RESEARCH_JOB)
    if _RESEARCH_JOB["running"]:
        return jsonify({"ok": False, "message": "Research is already running"})

    def job():
        from src.analyst import refine
        from src.analyst.strategies import history
        _RESEARCH_JOB.update(running=True, progress="Fetching history…", error=None)
        try:
            c2 = kora_connection()
            import src.analyst.research as RS
            orig = RS.evaluate

            def tracked(code, *a, **k):
                _RESEARCH_JOB["progress"] = f"Testing strategies on {code}…"
                return orig(code, *a, **k)
            RS.evaluate = tracked
            try:
                from src.live.sources import resolve_source_name
                src_name = resolve_source_name()
                refine.run_research(c2, lambda m, tf, n: history(m, tf, n, src_name), src_name)
            finally:
                RS.evaluate = orig
            _RESEARCH_JOB["progress"] = "Done"
        except Exception as e:
            _RESEARCH_JOB["error"] = str(e)
        finally:
            _RESEARCH_JOB["running"] = False
    threading.Thread(target=job, daemon=True).start()
    return jsonify({"ok": True, "message": "Research started - this takes a few minutes. You can keep using the hub."})


@app.route("/api/preset")
def api_preset():
    from src.analyst import library as L
    from src.analyst import rules as R
    pid = request.args.get("id") or ""
    if pid not in L.BY_ID:
        return jsonify({"error": "unknown preset"}), 404
    return jsonify({"params": R.norm(L.preset_params(pid, int(request.args.get("variant") or 0), request.args.get("tf") or "H1")),
                    **{k: L.BY_ID[pid][k] for k in ("name", "family", "evidence")}})


@app.route("/api/indicators")
def api_indicators():
    from src.analyst import indicators as IND
    return jsonify(IND.catalog())


def _bt_summary(bt: dict, strategy: dict) -> str:
    from src.analyst import strategies as ST
    return ST.summary(bt, strategy)


@app.route("/api/strategies", methods=["POST"])
def api_strategies():
    import copy
    import re
    import uuid as _uuid
    from src.analyst import library as L
    from src.analyst import rules as R
    from src.analyst import strategies as ST
    from src.analyst.config import by_code
    from src.analyst.research import spread_for
    from src.store.db import get_quotes
    conn = _conn()
    body = request.get_json(force=True) or {}
    cur = kv_get(conn, "settings", {}) or {}
    settings = get_settings(conn)
    strats = [copy.deepcopy(s) for s in ST.saved(settings)]
    act, sid = body.get("action"), body.get("id")
    find = next((s for s in strats if s["id"] == sid), None)

    def save(msg, **extra):
        cur["strategies"] = strats
        kv_set(conn, "settings", cur)
        return jsonify({"ok": True, "message": msg, **extra})

    def clean_instruments(v):
        if isinstance(v, list):
            v = ",".join(v)
        return [c for c in re.split(r"[,\s]+", (v or "").upper()) if c][:20]

    if act == "mode":
        if body.get("mode") not in ("kora", "mine", "both"):
            return jsonify({"ok": False, "message": "Unknown mode"}), 400
        cur.setdefault("modes", {})[body["code"]] = body["mode"]
        kv_set(conn, "settings", cur)
        return jsonify({"ok": True, "message": f"{body['code']}: plans from {body['mode']} from the next cycle"})
    if act == "active":
        cur.setdefault("active_strategy", {})[body["code"]] = sid or ""
        kv_set(conn, "settings", cur)
        return jsonify({"ok": True, "message": f"{body['code']}: " + (f"using {find['name']}" if find else "no strategy")})
    if act == "create":
        nid = "s_" + _uuid.uuid4().hex[:8]
        src = body.get("from", "blank")
        if src == "preset" and body.get("preset") in L.BY_ID:
            st = L.as_strategy(body["preset"], int(body.get("variant") or 0), body.get("tf") or "M15", sid=nid)
            st["name"] = (body.get("name") or L.BY_ID[body["preset"]]["name"] + " (mine)")[:48]
            st.pop("source", None)
        elif src == "convert" and find:
            st = {"id": nid, "name": (find["name"] + " (rules)")[:48], "template": "rules", "instruments": list(find.get("instruments") or []),
                  "params": ST.to_rules(find), "notes": find.get("notes", "")}
        else:
            st = {"id": nid, "name": (body.get("name") or "New strategy")[:48], "template": "rules", "instruments": [],
                  "notes": "", "params": {"entry_tf": "M15", "mirror": True, "long": [
                      {"a": {"ind": "ema", "params": {"period": 20}}, "op": "crosses_above", "b": {"ind": "ema", "params": {"period": 50}}}],
                      "stop": {"type": "atr", "mult": 1.5}, "exit": "fixed_r", "tp_r": 1.5}}
        if body.get("params"):
            st["params"] = body["params"]
        strats.append(st)
        return save(f"Created {st['name']}", id=nid)
    if act == "save_rules" and find:
        params = body.get("params") or {}
        try:
            R.norm(params)
            for c in (params.get("long") or []) + (params.get("short") or []):
                assert c.get("op") in R.OPS
        except Exception as e:
            return jsonify({"ok": False, "message": f"Those rules don't parse: {e}"}), 400
        if params.get("engine") == "smc":
            from src.analyst.smc import MODELS, params_for
            if params.get("model") not in MODELS:
                return jsonify({"ok": False, "message": "Unknown model"}), 400
            params = {k: v for k, v in params_for(params).items() if not k.startswith("_")}
        elif not params.get("long") and not params.get("short"):
            return jsonify({"ok": False, "message": "Add at least one entry rule"}), 400
        find.update({"template": "rules", "params": params, "name": (body.get("name") or find["name"]).strip()[:48],
                     "notes": (body.get("notes") or "").strip()[:3000], "instruments": clean_instruments(body.get("instruments"))})
        return save(f"Saved {find['name']}")
    if act == "save" and find:
        d = body.get("data") or {}
        num = {"fast": (2, 400), "slow": (3, 800), "zone_ema": (1, 200), "zone_lookback": (30, 2000), "buy_zone": (0, 50),
               "sell_zone": (50, 100), "zone_within": (0, 200), "confirm_bars": (1, 10), "max_late_bars": (0, 20),
               "stop_atr": (0.2, 10), "max_hold": (2, 500)}
        for k, (lo, hi) in num.items():
            if k in d and str(d[k]).strip() != "":
                v = float(d[k])
                find["params"][k] = max(lo, min(hi, v if k == "stop_atr" else int(v)))
        choices = {"entry_tf": ("M5", "M15"), "htf": ("none", "M30", "H1"), "directions": ("both", "drift", "long", "short"),
                   "stop": ("swing", "atr"), "exit": tuple(ST.EXITS)}
        for k, ok in choices.items():
            if d.get(k) in ok:
                find["params"][k] = d[k]
        if find["params"]["fast"] >= find["params"]["slow"]:
            return jsonify({"ok": False, "message": "The fast EMA must be shorter than the slow EMA"}), 400
        find["name"] = (d.get("name") or find["name"]).strip()[:48]
        find["notes"] = (d.get("notes") or "").strip()[:600]
        find["instruments"] = clean_instruments(d.get("instruments"))
        return save(f"Saved {find['name']}. Run a backtest to see how it does.")
    if act == "duplicate" and find:
        strats.append({**copy.deepcopy(find), "id": "s_" + _uuid.uuid4().hex[:8], "name": (find["name"] + " (copy)")[:48], "instruments": []})
        return save("Duplicated - tweak the copy and compare the backtests", id=strats[-1]["id"])
    if act == "delete" and find:
        strats[:] = [s for s in strats if s["id"] != sid]
        store = kv_get(conn, "strategy_bt", {}) or {}
        store.pop(sid, None)
        kv_set(conn, "strategy_bt", store)
        return save(f"Deleted {find['name']}")
    if act == "backtest":
        meta = by_code().get((body.get("code") or "").upper())
        if not meta:
            return jsonify({"ok": False, "message": "Pick an instrument"}), 400
        if body.get("params") is not None:        # unsaved builder state
            target = {"id": sid or "draft", "name": body.get("name") or "Draft", "template": "rules", "params": R.norm(body["params"])}
        elif body.get("preset") in L.BY_ID:
            target = L.as_strategy(body["preset"], int(body.get("variant") or 0), body.get("tf") or "M15")
            target["params"] = R.norm(target["params"])
        elif find:
            target = find
        else:
            return jsonify({"ok": False, "message": "Unknown strategy"}), 400
        try:
            tf = target["params"]["entry_tf"]
            candles = ST.history(meta, tf, int(body.get("bars") or ST.bars_for_backtest(tf)))
            bt = ST.run_backtest(candles, target, meta, spread_for(meta["code"], get_quotes(conn)))
        except Exception as e:
            return jsonify({"ok": False, "message": f"Backtest failed: {e}"}), 500
        if find and body.get("params") is None:
            store = kv_get(conn, "strategy_bt", {}) or {}
            store.setdefault(sid, {})[meta["code"]] = ST.compact(bt)
            kv_set(conn, "strategy_bt", store)
        return jsonify({"ok": True, "message": _bt_summary(bt, target), "bt": ST.compact(bt)})
    if act == "league":
        meta = by_code().get((body.get("code") or "").upper())
        tf = body.get("tf") or "H1"
        if not meta or tf not in R.TF_MIN:
            return jsonify({"ok": False, "message": "Pick an instrument and timeframe"}), 400
        try:
            candles = ST.history(meta, tf, int(body.get("bars") or 8000))
        except Exception as e:
            return jsonify({"ok": False, "message": f"Couldn't fetch history: {e}"}), 500
        cost = spread_for(meta["code"], get_quotes(conn))
        rows = []
        entries = [("my:" + s["id"], s["name"] + " (yours)", {**ST.to_rules(s), "entry_tf": tf}) for s in strats]
        entries += [("lib:" + p["id"], p["name"], L.preset_params(p["id"], 0, tf)) for p in L.PRESETS]
        for ref, name, params in entries:
            try:
                g = R.run(candles, params, meta, exits=[R.norm(params)["exit"]], cost=cost)[0]
                rows.append({"ref": ref, "name": name, "exit": g["exit_name"], **g["all"]})
            except Exception as e:
                rows.append({"ref": ref, "name": name, "error": str(e), "n": 0})
        rows.sort(key=lambda r: (r.get("n", 0) >= 15, r.get("expectancy") or -9), reverse=True)
        return jsonify({"ok": True, "rows": rows, "bars": len(candles), "from": candles[0]["time"] if candles else None,
                        "to": candles[-1]["time"] if candles else None, "cost": cost,
                        "message": f"{len(rows)} strategies on {meta['code']} {tf}, own exits, spread charged"})
    if act == "stored" and find:
        bt = ((kv_get(conn, "strategy_bt", {}) or {}).get(sid) or {}).get((body.get("code") or "").upper())
        return jsonify({"ok": bool(bt), "bt": bt, "message": _bt_summary(bt, find) if bt else "No stored backtest"})
    return jsonify({"ok": False, "message": "Unknown action"}), 400


@app.route("/api/strategy-marks")
def api_strategy_marks():
    """Entries/exits of a strategy on the chart's candles (yours, a library preset, or a draft)."""
    from src.analyst import library as L
    from src.analyst import rules as R
    from src.analyst import strategies as ST
    from src.analyst.research import spread_for
    from src.store.db import get_quotes
    conn = _conn()
    code = (request.args.get("code") or "").upper()
    meta = by_code().get(code)
    ref = request.args.get("ref") or ""
    tf = request.args.get("tf") or "M15"
    if not meta:
        return jsonify({"error": "unknown instrument"}), 400
    if tf == "W1":
        return jsonify({"error": "Strategy signals run on M1 to D1. W1 is for reading the bigger picture."}), 400
    if ref.startswith("lib:"):
        _, pid, v = (ref.split(":") + ["0"])[:3]
        params = L.preset_params(pid, int(v or 0), tf)
        name = L.BY_ID[pid]["name"]
    else:
        st = ST.by_id(get_settings(conn)).get(ref)
        if not st:
            return jsonify({"error": "unknown strategy"}), 404
        params, name = {**ST.to_rules(st), "entry_tf": tf}, st["name"]
    if params.get("engine") == "smc":
        from src.analyst.smc import MODEL_TF
        need = MODEL_TF[params.get("model", "A")]
        if need != tf:
            return jsonify({"error": f"{name} runs on {need} - switch the chart to {need}"})
        params["entry_tf"] = need
    candles = _chart_candles(conn, meta, tf, min(5000, int(request.args.get("count") or 1500)))
    out = R.signals_for_chart(candles, params, meta, spread_for(code, get_quotes(conn)))
    out["name"] = name
    return jsonify(out)


@app.route("/positions")
def positions():
    conn = _conn()
    trades = get_trades(conn)
    acct = D.account_state(conn, trades)
    pos = D.enrich_positions(conn, acct["positions"], acct["equity"])
    risk = D.risk_model(conn, acct, pos)
    from src.store import accounts as AC
    for e in AC.extras(conn, max_age_h=0.5):
        pos += [{**p, "acct_kind": "demo"} for p in D.enrich_positions(conn, e["positions"], (e.get("account") or {}).get("equity"))]
    from src.analyst.position_watch import ACTIONS
    watch = kv_get(conn, "position_watch", {}) or {}
    for p in pos:     # the position manager's current call for each trade
        last = (watch.get(str(p["id"])) or {}).get("last") or {}
        if last.get("action") and last["action"] != "HOLD":
            sev, emoji, head = ACTIONS[last["action"]]
            p["next"] = {"emoji": emoji, "text": head, "tone": "r" if sev >= 3 else "a", "reasons": last.get("reasons") or []}
    s2c = D.symbol_to_code()
    tab = request.args.get("tab", "open")
    hsym, hdays = request.args.get("sym", ""), request.args.get("days", 30, type=int)
    rk = {}
    if tab == "risk":     # the full risk breakdown lives here as a tab
        pnls = [t["pnl"] for t in trades]
        prim = [p for p in pos if p.get("acct_kind") != "demo"]
        rk = {"rm": risk if len(prim) == len(pos) else D.risk_model(conn, acct, prim), "var95": D.historical_var(trades),
              "exp_dd": D.bootstrap_drawdown(pnls), "trade_days": len(D.daily_pnl(trades))}
    since = (datetime.now(timezone.utc) - timedelta(days=hdays)).isoformat() if hdays else ""
    hist = [{**t, "code": s2c.get(t["symbol"], t["symbol"]),
             "dur": D.duration(t["open_time"], D.parse_dt(t["close_time"]))}
            for t in reversed(trades) if (not hsym or t["symbol"] == hsym) and t["close_time"] >= since]
    by_sym: dict = {}
    for t in trades:
        b = by_sym.setdefault(t["symbol"], {"symbol": t["symbol"], "code": s2c.get(t["symbol"], t["symbol"]), "trades": [], "open": 0, "open_pl": 0.0})
        b["trades"].append(t)
    for p in pos:
        b = by_sym.setdefault(p["symbol"], {"symbol": p["symbol"], "code": p["code"], "trades": [], "open": 0, "open_pl": 0.0})
        b["open"] += 1
        b["open_pl"] += p["pnl"]
    sym_rows = []
    for b in by_sym.values():
        st = D.quant_stats(b.pop("trades"), None) if b.get("trades") is not None else {}
        sym_rows.append({**b, **{k: st.get(k) for k in ("trades", "win_rate", "net", "pf", "avg_win", "avg_loss")}})
    sym_rows.sort(key=lambda r: -((r["net"] or 0) + r["open_pl"]))
    a = acct["account"]
    margin_level = (acct["equity"] / acct["margin"] * 100) if acct.get("margin") and acct.get("equity") else None
    pf = None
    if tab == "costs":           # S7.04: costs, coverage, exposure groups, adherence; actual/demo/paper/shadow apart
        from src.dashboard import portfolio as PF
        pf = PF.view(conn, trades, pos)
    return render_template("positions.html", active="positions", acct=acct, pos=pos, risk=risk, tab=tab, **rk, hist=hist[:300], pf=pf,
                           hist_stats=D.quant_stats(list(reversed(hist)), None) if hist else {}, hsym=hsym, hdays=hdays,
                           symbols=sorted({t["symbol"] for t in trades}), sym_rows=sym_rows, margin_level=margin_level,
                           sync=kv_get(conn, "history_sync"), a=a, orders=kv_get(conn, "orders", []) or [],
                           quotes=get_quotes(conn), cat=by_code())


@app.route("/risk")
def risk():
    """Risk now lives as a tab on Positions."""
    return redirect(url_for("positions", tab="risk"))


@app.route("/analytics")
def analytics():
    conn = _conn()
    trades = get_trades(conn)
    acct = D.account_state(conn, trades)
    q = D.quant_stats(trades, acct["balance"])
    curve, curve_label = _equity_curve(conn, trades, q)
    return render_template("analytics.html", active="analytics", q=q, n=len(trades), curve=curve, curve_label=curve_label,
                           months=D.monthly_returns(trades, q.get("start_balance")) if trades else [],
                           hist=D.histogram(trades, q.get("r_values", [])) if trades else None,
                           strats=D.strategy_rows(trades), by_hour=breakdown_by_hour(trades),
                           by_weekday=breakdown_by_weekday(trades))


@app.route("/journal")
def journal():
    conn = _conn()
    flt = request.args.get("f", "all")
    fsym, fsetup, falign = request.args.get("sym", ""), request.args.get("setup", ""), request.args.get("align", "")
    fq, fstart, fend = request.args.get("q", "").strip().lower(), request.args.get("start", ""), request.args.get("end", "")
    facct = request.args.get("acct", "")
    from src.store import accounts as AC
    areg = AC.registry(conn)
    all_trades = [t for t in reversed(get_trades(conn)) if not facct or AC.kind(areg, t["account_id"]) == facct]
    trades = [t for t in all_trades if (not fsym or t["symbol"] == fsym) and (not fsetup or (t.get("setup") or "Untagged") == fsetup)
              and (not fstart or t["close_time"][:10] >= fstart) and (not fend or t["close_time"][:10] <= fend)
              and (not fq or fq in ((t.get("notes") or "") + " " + (t.get("setup") or "") + " " + t["symbol"]).lower())]
    flags = defaultdict(list)
    for f in get_flags(conn):
        flags[f["trade_id"]].append(f)
    charts = get_trade_charts(conn)
    s2c = D.symbol_to_code()
    from src.analyst import journal as JR
    plans = kv_get(conn, JR.PLANS_KEY, {}) or {}
    entries = []
    for t in trades:
        fl = flags.get(t["id"], [])
        if flt == "wins" and t["pnl"] <= 0 or flt == "losses" and t["pnl"] >= 0 or flt == "flagged" and not fl:
            continue
        if flt == "unreviewed" and (t.get("notes") or JR.completeness(t) >= 0.6):
            continue
        code = s2c.get(t["symbol"])
        note, align, suggest = None, None, None
        kbias, ktf, kconf, kplan = None, None, None, None
        if code:
            opened = D.parse_dt(t["open_time"])
            near = analyses_between(conn, code, (opened - timedelta(hours=6)).isoformat(), opened.isoformat())
            if near:
                rep = near[0]
                want = "long" if t["direction"] == "buy" else "short"
                cand = next((c for c in rep["candidates"] if c["direction"] == want), None)
                kbias, ktf = rep.get("bias"), (cand or {}).get("timeframe") or rep.get("exec_tf")
                kconf, kplan = rep.get("confidence"), (f"{cand['setup_name']} {want} · {cand['timeframe']} · score {cand['confidence']}" if cand else None)
                if cand:
                    align = "aligned"
                    suggest = cand["setup_name"]
                    note = f"Aligned with Kora: {cand['setup_name']} {want} was live at entry (setup score {cand['confidence']}, {cand['levels_text']})."
                elif rep["bias"] != "Neutral" and (rep["bias"] == "Bullish") != (want == "long"):
                    align = "against"
                    note = f"Against Kora's {rep['bias'].lower()} bias (conviction {rep['confidence']}) at entry — no matching setup was active."
                else:
                    align = "discretionary"
                    note = f"Discretionary — Kora had no {want} setup at entry (bias {rep['bias'].lower()}, regime {rep['regime']['primary'].lower()})."
        if falign and align != falign:
            continue
        if fl:
            note = (note + " " if note else "") + "Flagged: " + "; ".join(f["detail"] or f["rule_id"] for f in fl) + "."
        r = t["pnl"] / t["risk_amount"] if t.get("risk_amount") else None
        kr = None
        if t.get("kora_review"):
            try:
                kr = json.loads(t["kora_review"])
            except (TypeError, ValueError):
                kr = None
        entries.append({**t, "code": code or t["symbol"], "flags": fl, "suggest": suggest, "chart": charts.get(t["id"]), "kora_note": note, "r": r, "kreview": kr,
                        "dur": D.duration(t["open_time"], D.parse_dt(t["close_time"])),
                        "ex": JR.execution(t, plans), "jd": JR.details(t), "done": JR.completeness(t), "kbias": kbias, "ktf": ktf, "kconf": kconf, "kplan": kplan,
                        "reviewed": JR.completeness(t) >= 0.6 or bool(t.get("notes"))})
    shown = entries[:120]
    summary = D.quant_stats([e for e in reversed(entries)], None) if entries else {}
    from src.analyst import memory as KM
    kz, kz_leak = _kaizen_card(conn, all_trades), None
    try:
        from src.analyst import growth as GR
        lk = GR.profile(conn).get("leaks") or []
        kz_leak = lk[0]["text"] if lk else None
    except Exception:
        pass
    return render_template("journal.html", active="journal", JR=JR, kz=kz, kz_leak=kz_leak, entries=shown, n_match=len(entries), f=flt, summary=summary, lessons=KM.lessons(conn, 8),
                           symbols=sorted({t["symbol"] for t in all_trades}),
                           setups=sorted({t.get("setup") or "Untagged" for t in all_trades}),
                           args={"sym": fsym, "setup": fsetup, "align": falign, "q": request.args.get("q", ""),
                                 "start": fstart, "end": fend})


@app.route("/scanner")
def scanner():
    conn = _conn()
    rows = sorted(D.instrument_rows(conn), key=lambda r: -(r["score"] or -1))
    return render_template("scanner.html", active="scanner", rows=rows, sparks=kv_get(conn, "sparklines", {}) or {})


@app.route("/calendar")
def econ_calendar():
    conn = _conn()
    imp = request.args.get("imp", "all")
    cal, fetched = kv_get(conn, "calendar", []) or [], None
    if not cal:  # service not running yet - fetch once directly so the page isn't empty
        try:
            from src.analyst.fundamentals import fetch_calendar
            cal = fetch_calendar()
            kv_set(conn, "calendar", cal)
        except Exception as e:
            print(f"calendar fetch failed: {e}", file=sys.stderr)
    from src.analyst.config import in_view
    watched = {c for m in in_view(get_settings(_conn())) for c in m.get("currencies", [])}
    now = datetime.now(timezone.utc)
    days: dict[str, list] = defaultdict(list)
    for e in cal:
        t = D.parse_dt(e["time"])
        if t < now - timedelta(hours=12) or (imp != "all" and e["impact"] != imp):
            continue
        if imp == "all" and e["impact"] in ("Low", "Non-Economic", "Holiday") and e["currency"] not in watched:
            continue
        affects = [m["code"] for m in instruments() if e["currency"] in m.get("currencies", [])]
        try:                     # X1: the actual figure, when Kora has seen it (BLS, with when it was first seen)
            from src.ingest import releases as RL
            act = RL.actual_for(conn, e)
        except Exception:
            act = None
        days[t.date().isoformat()].append({**e, "t": t, "affects": affects, "actual": act})
    groups = []
    for d, evs in sorted(days.items()):
        dd = date.fromisoformat(d)
        label = ("Today — " if dd == now.date() else "Tomorrow — " if dd == now.date() + timedelta(days=1) else "") + dd.strftime("%a %d %b")
        groups.append({"day": label, "events": sorted(evs, key=lambda e: e["t"])})
    return render_template("econ_calendar.html", active="calendar", groups=groups, imp=imp, watched=watched)


@app.route("/insights")
def insights():
    return render_template("insights.html", active="insights", llm_ok=llm.available(),
                           n_trades=len(get_trades(_conn())))


@app.route("/settings")
def settings_page():
    conn = _conn()
    keys = []
    for env, label, desc in (("METAAPI_TOKEN", "MetaApi token", "MT5 bridge - live data & history"),
                             ("ANTHROPIC_API_KEY", "Anthropic API key", "Ask Kora chat & narratives"),
                             ("TELEGRAM_BOT_TOKEN", "Telegram bot token", "Push alerts"),
                             ("DERIV_API_TOKEN", "Deriv API token", "Deriv-native history")):
        v = os.environ.get(env) or ""
        keys.append({"env": env, "label": label, "desc": desc, "set": bool(v),
                     "masked": ("•" * 16 + v[-4:]) if len(v) > 8 else ("set" if v else "not set")})
    from src.analyst.config import watchlist_codes
    from src.analyst.setups import SETUP_NAMES
    exp: dict = {}
    for (code, setup, _dir), r in get_setup_stats(conn).items():
        e = exp.setdefault((code, setup), {"n": 0, "sum": 0.0})
        e["n"] += r["n"]
        e["sum"] += r["expectancy"] * r["n"]
    setup_exp = {f"{c}:{s}": {"n": e["n"], "exp": e["sum"] / e["n"]} for (c, s), e in exp.items() if e["n"]}
    return render_template("settings.html", active="settings", keys=keys, channels=notify.channels(),
                           setup_names=SETUP_NAMES, setup_exp=setup_exp,
                           watched=watchlist_codes(get_settings(conn)),
                           instruments=in_view(get_settings(conn)),
                           n_catalog=len(instruments()), defaults=DEFAULT_SETTINGS, llm_ok=llm.available(), llm_st=llm.status(),
                           deriv_ok=bool(os.environ.get("DERIV_API_TOKEN")),
                           mt5_pkg=__import__("src.ingest.mt5_local", fromlist=["available"]).available(),
                           mt5_probe=kv_get(conn, "mt5_probe"),
                           metaapi_ok=bool(os.environ.get("METAAPI_TOKEN") and os.environ.get("METAAPI_ACCOUNT_ID")))


# ============================================================ legacy pages
@app.route("/trades")
def trades_view():
    source = request.args.get("source") or None
    trades = list(reversed(get_trades(_conn(), source=source)))
    return render_template("trades.html", active="journal", sub="trades", trades=trades, source=source)


@app.route("/trades/<trade_id>", methods=["GET", "POST"])
def trade_detail(trade_id):
    conn = _conn()
    if request.method == "POST":
        upsert_annotation(conn, trade_id, setup=request.form.get("setup") or None,
                          emotion=request.form.get("emotion") or None, notes=request.form.get("notes") or None,
                          risk_amount=float(request.form["risk_amount"]) if request.form.get("risk_amount") else None)
        flash("Saved.", "g")
        return redirect(url_for("trade_detail", trade_id=trade_id))
    trade = get_trade(conn, trade_id)
    if trade is None:
        flash(f"No trade with id {trade_id}.", "r")
        return redirect(url_for("journal"))
    return render_template("trade_detail.html", active="journal", sub="trades", trade=trade,
                           chart=get_trade_charts(conn).get(trade_id),
                           flags=[f for f in get_flags(conn) if f["trade_id"] == trade_id])


@app.route("/mistakes")
def mistakes_view():
    flags = list(reversed(get_flags(_conn())))
    counts: dict[str, int] = defaultdict(int)
    for f in flags:
        counts[f["rule_id"]] += 1
    return render_template("mistakes.html", active="analytics", sub="mistakes", flags=flags,
                           counts=sorted(counts.items(), key=lambda kv: -kv[1]))


@app.route("/backtests")
def backtests_view():
    runs = []
    if BACKTESTS_DIR.exists():
        for path in sorted(BACKTESTS_DIR.glob("*.json"), reverse=True):
            try:
                d = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            runs.append({"filename": path.name, "symbol": d.get("code") or d.get("symbol"), "range": d.get("candle_range", {}),
                         "stats": d.get("stats", {}), "starting_balance": d.get("starting_balance"),
                         "ending_balance": d.get("ending_balance"), "kind": d.get("kind", "csv"), "tf": d.get("tf"),
                         "days": d.get("days"), "engine": d.get("engine_version")})
    from src.analyst.setups import SETUP_NAMES
    return render_template("backtests.html", active="backtests", runs=runs, catalog=instruments(),
                           setup_names=SETUP_NAMES, watched=__import__("src.analyst.config", fromlist=["x"]).watchlist_codes())


@app.route("/backtests/<filename>")
def backtest_detail(filename):
    path = BACKTESTS_DIR / Path(filename).name
    d = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if d.get("kind") == "kora":
        return render_template("backtest_kora.html", active="backtests", sub="backtests", filename=filename, d=d,
                               curve=D.svg_path([0.0] + d.get("curve", [])), meta=by_code().get(d.get("code"), {}))
    return render_template("backtest_detail.html", active="backtests", sub="backtests", filename=filename, data=d)


@app.route("/api/backtest", methods=["POST"])
def api_backtest():
    from src.analyst import backtest
    body = request.get_json(force=True) or {}
    meta = by_code().get((body.get("code") or "").upper())
    if not meta:
        return jsonify({"ok": False, "message": "Pick an instrument."}), 400
    try:
        res = backtest.run(meta, tf=body.get("tf", "H1"), days=int(body.get("days", 180)),
                           setups=body.get("setups") or None, risk_usd=float(body.get("risk_usd", 100)))
    except Exception as e:
        print(f"backtest failed: {e}", file=sys.stderr)
        return jsonify({"ok": False, "message": str(e)}), 500
    return jsonify({"ok": True, "file": backtest.save(res), "trades": res["stats"]["trades"]})


@app.route("/pnl-calendar")
def pnl_calendar():
    today = date.today()
    year = request.args.get("year", type=int, default=today.year)
    month = request.args.get("month", type=int, default=today.month)
    trades = get_trades(_conn())
    pnl, cnt = defaultdict(float), defaultdict(int)
    for t in trades:
        pnl[t["close_time"][:10]] += t["pnl"]
        cnt[t["close_time"][:10]] += 1
    mx = max([abs(v) for v in pnl.values()] + [1.0])
    grid = [[{"date": d, "in_month": d.month == month, "pnl": pnl.get(d.isoformat()), "n": cnt.get(d.isoformat(), 0),
              "i": abs(pnl.get(d.isoformat(), 0)) / mx} for d in w]
            for w in calendar_module.Calendar(0).monthdatescalendar(year, month)]
    total = sum(v for k, v in pnl.items() if k[:7] == f"{year:04d}-{month:02d}")
    pm, py = (month - 1 or 12), (year - 1 if month == 1 else year)
    nm, ny = (month % 12 + 1), (year + 1 if month == 12 else year)
    return render_template("pnl_calendar.html", active="analytics", sub="pnl", grid=grid, total=total,
                           month_name=calendar_module.month_name[month], year=year, pm=pm, py=py, nm=nm, ny=ny)


@app.route("/proposals")
def proposals_redirect():
    flash("Kora is analysis-only now - trade ideas live on the Kora page as entry plans.", "b")
    return redirect(url_for("kora"))


# ===================================================================== APIs
_TRADES_CACHE: dict = {}


def trades_cached(conn) -> list[dict]:
    """get_trades(conn) for /api/live, reused while no trade was added (and for at most 5 minutes): /api/live runs every
    2 s on every open tab, and reading thousands of trades each time was most of its cost. It only needs today's P/L
    and the last balance, so notes edited meanwhile don't matter here."""
    try:
        sig = tuple(conn.execute("SELECT COUNT(*), MAX(close_time), MAX(rowid) FROM trades").fetchone())
        key = str(conn.execute("PRAGMA database_list").fetchone()[2])
    except Exception:
        return get_trades(conn)
    hit = _TRADES_CACHE.get(key)
    if hit and hit[0] == sig and time.time() - hit[2] < 300:
        return hit[1]
    out = get_trades(conn)
    _TRADES_CACHE[key] = (sig, out, time.time())
    return out


@app.route("/api/live")
def api_live():
    conn = _conn()
    trades = trades_cached(conn)
    feed = D.feed_status(conn)
    acct = D.account_state(conn, trades)
    vals: dict[str, list] = {}

    def put(k, text, t=None):
        vals[k] = [text, t]

    put("equity", D.money(acct["equity"]))
    put("balance", "Balance " + D.money(acct["balance"]))
    put("openpl", D.smoney(acct["open_pl"]), D.tone(acct["open_pl"]))
    put("openpl-side", D.smoney(acct["open_pl"]) + " open", D.tone(acct["open_pl"]))
    put("daypl", D.smoney(acct["day_pl"]), D.tone(acct["day_pl"]))
    put("dd", D.pct(acct["drawdown_pct"]) if acct["drawdown_pct"] is not None else "—")
    put("freemargin", D.money(acct["free_margin"]))
    quotes = {}
    for r in D.instrument_rows(conn):
        put(f"q:{r['code']}:price", r["price_s"])
        put(f"q:{r['code']}:chg", r["chg_s"], r["chg_t"])
        if r["price"]:
            quotes[r["code"]] = r["price"]
    for p in D.enrich_positions(conn, acct["positions"], acct["equity"]):
        put(f"pos:{p['id']}:cur", p["cur_s"])
        put(f"pos:{p['id']}:pnl", p["pnl_s"], p["pnl_t"])
    hb = feed.get("hb") or {}
    last = list_decisions(conn, 1)
    return jsonify({
        "values": vals, "quotes": quotes, "feed": {"online": feed["online"], "source": feed["source"],
                                                   "latency": feed.get("latency"), "fresh": feed.get("fresh"),
                                                   "age": round(feed["age"], 1) if feed.get("age") is not None else None,
                                                   "state": feed["state"],
                                                   "feed_ok": feed.get("feed_ok", True), "feed_error": feed.get("feed_error"),
                                                   "broker_connected": feed.get("broker_connected", True)},
        "positions": len(acct["positions"]), "mood": "content" if (acct["day_pl"] or 0) >= 0 else "concerned",
        "last_decision": last[0] if last else None, "next_cycle": hb.get("next_cycle"),
    })


_CANDLE_CACHE: dict = {}


CHART_TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400, "W1": 604800}


def _chart_candles(conn, meta: dict, tf: str, count: int) -> list[dict]:
    """Candles exactly as the chart shows them (same source, same sim scaling),
    so strategy signals line up with the candles on screen. Cached for a few
    seconds: the chart, Kora's answers and strategy marks reuse one fetch."""
    key = (meta["code"], tf, count)
    hit = _CANDLE_CACHE.get(key)
    ttl = 8 if tf in ("M1", "M5") else 15
    if hit and time.time() - hit[0] < ttl:
        return [dict(c) for c in hit[1]]
    out = _fetch_chart_candles(conn, meta, tf, count)
    if len(_CANDLE_CACHE) > 60:
        _CANDLE_CACHE.clear()
    _CANDLE_CACHE[key] = (time.time(), out)
    return [dict(c) for c in out]


_VIEWS: dict = {}


def note_chart_view(conn, code: str) -> None:
    """Tell the service this market is on screen, so it streams its live price for the next 15 minutes
    (kv chart_views; written at most once a minute per market)."""
    t = time.time()
    if t - _VIEWS.get(code, 0) < 60:
        return
    _VIEWS[code] = t
    try:
        views = kv_get(conn, "chart_views", {}) or {}
        cut = datetime.now(timezone.utc) - timedelta(days=1)
        views = {k: v for k, v in views.items() if v and datetime.fromisoformat(v) >= cut}
        views[code] = datetime.now(timezone.utc).isoformat()
        kv_set(conn, "chart_views", views)
    except Exception:
        pass


def _fetch_chart_candles(conn, meta: dict, tf: str, count: int) -> list[dict]:
    from src.ingest import history as HIST
    from src.live.sources import fetch_candles_sync, resolve_source_name
    feed = D.feed_status(conn)
    name = feed["source"] if feed["online"] else resolve_source_name()
    store = name if name in ("mt5", "deriv") else None     # stored per source: MT5 and Deriv prices differ slightly
    if tf == "W1":                  # Deriv's feed stops at a day: weeks are built from daily bars (src/ingest/resample.py)
        from src.ingest import resample as RS
        daily, _ = HIST.get_sync(store, meta["code"], "D1", min(5000, count * 7), lambda n: fetch_candles_sync(meta, "D1", n, name))
        candles = RS.weekly(daily)[-count:]
    else:
        # stored bars first, then only the bars since (src/ingest/history.py): a chart no longer re-downloads its history
        candles, _ = HIST.get_sync(store, meta["code"], tf, count, lambda n: fetch_candles_sync(meta, tf, n, name))
    q = get_quotes(conn).get(meta["code"]) or {}
    if q.get("price") and candles and feed["sim"]:
        scale = q["price"] / candles[-1]["close"]
        for c in candles:
            for k in ("open", "high", "low", "close"):
                c[k] *= scale
    return candles


def position_overlays(conn, code: str) -> list[dict]:
    """K09-a: your open positions as solid, read-only lines, with money and R where the stop is known.
    Live and demo both shown; demo is labelled. Nothing here can move or close anything."""
    from src.store import accounts as AC
    try:
        pos = [p for p in AC.all_positions(conn) if (p.get("code") or p.get("symbol")) == code]
    except Exception:
        pos = [p for p in kv_get(conn, "positions", []) or [] if p.get("code") == code]
    try:
        equity = (kv_get(conn, "account") or {}).get("equity")
        pos = D.enrich_positions(conn, pos, equity)
    except Exception:
        pass
    out = []
    for p in pos:
        buy = p["direction"] == "buy"
        tag = "Your " + ("demo " if p.get("acct_kind") == "demo" else "") + p["direction"].upper() + (f" {p['volume']}" if p.get("volume") else "")
        o, sl, tp, cur = p.get("open_price"), p.get("stop_loss"), p.get("take_profit"), p.get("current_price")
        risk = abs(o - sl) if o is not None and sl else None
        r_now = ((cur - o) if buy else (o - cur)) / risk if risk and cur is not None else None
        pnl = (p.get("profit") or 0) + (p.get("swap") or 0)
        lab = tag + f" {D.smoney(pnl)}" + (f" {r_now:+.2f}R" if r_now is not None else "")
        common = {"pos": True, "kind": "position", "width": 1.8}
        out.append({**common, "price": o, "label": lab, "color": "#9bd35a" if buy else "#ff6b61", "dash": False})
        if sl:
            m = f" {D.smoney(p['to_stop'])}" if p.get("to_stop") is not None else ""
            out.append({**common, "price": sl, "label": f"Your SL{m} (-1R)", "color": "#ff6b61", "dash": False, "width": 1.2})
        if tp:
            rr = abs(tp - o) / risk if risk else None
            m = f" +{D.money(p['to_target'])}" if p.get("to_target") is not None else ""
            out.append({**common, "price": tp, "label": f"Your TP{m}" + (f" (+{rr:.1f}R)" if rr else ""), "color": "#9bd35a",
                        "dash": False, "width": 1.2})
        if not sl:
            out[-1 if not tp else -2]["label"] += " · no stop"
    return out


@app.route("/api/chart/<code>")
def api_chart(code):
    code = code.upper()
    meta = by_code().get(code)
    if not meta:
        return jsonify({"error": "unknown instrument"}), 404
    tf = request.args.get("tf", "M15").upper()
    if tf not in CHART_TF_SECONDS:
        return jsonify({"error": f"Unknown timeframe {tf}. Use one of {', '.join(CHART_TF_SECONDS)}."}), 400
    conn = _conn()
    note_chart_view(conn, code)
    feed = D.feed_status(conn)
    asof = None
    if request.args.get("asof"):
        try:
            raw = request.args["asof"].strip().replace(" ", "+")      # an unencoded "+00:00" arrives as a space
            asof = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            asof = asof if asof.tzinfo else asof.replace(tzinfo=timezone.utc)
        except ValueError:
            return jsonify({"error": "asof must be an ISO date and time"}), 400
    try:
        count = max(60, min(request.args.get("count", 500, type=int), 5000))
        candles = _chart_candles(conn, meta, tf, 5000 if asof else count)
    except Exception as e:
        print(f"chart candles failed for {code}: {e}", file=sys.stderr)
        return jsonify({"error": f"Couldn't fetch candles: {e}"}), 502
    if asof:                        # S7.02: only what was known then - finished, available bars; no positions, no plan of today
        from src.ingest import asof as AO
        known, prov = AO.as_of(candles, tf, asof)
        dec = decision_at(conn, code, asof)
        ov = []
        if dec and dec.get("entry") is not None:
            for v, lab, col in ((dec["entry"], "Kora plan then: entry", "#29abe2"), (dec["stop"], "Kora plan then: SL", "#e0655f"),
                                (dec["tp1"], "Kora plan then: TP1", "#93c93f")):
                if v is not None:
                    ov.append({"price": v, "label": lab, "color": col, "dash": True, "kora": True, "kind": "plan"})
        return jsonify({"code": code, "name": meta["name"], "digits": meta["digits"], "tf": tf, "trades": [],
                        "candles": known[-count:], "overlays": ov, "levels": [], "plan": None, "bias": None,
                        "asof": {**prov, "decision": dec, "too_early": not known}})
    overlays = position_overlays(conn, code)
    rep = latest_analyses(conn).get(code)
    plan, levels = None, []
    if rep:
        if rep["candidates"]:
            c = rep["candidates"][0]
            plan = {"title": c.get("title") or f"{c.get('setup_name')} {c.get('direction')}", "confidence": c["confidence"],
                    "grade": c["grade"], "levels": c.get("levels_text"),
                    "entry": c["entry"], "stop": c["stop"], "tp1": c["tp1"], "rr1": c["rr1"]}
            for v, lab, col in ((c["entry"], "Kora plan entry", "#29abe2"), (c["stop"], "Kora plan SL", "#e0655f"),
                                (c["tp1"], "Kora plan TP1", "#93c93f"), (c.get("tp2"), "Kora plan TP2", "#93c93f")):
                if v is not None:     # hypothetical: dashed and faint, never confused with your real position
                    overlays.append({"price": v, "label": lab, "color": col, "dash": True, "kora": True, "kind": "plan"})
        levels = [{"price": lv["price"], "kind": lv["kind"], "tf": lv["tf"]} for lv in rep["key_levels"][:8]]
    trades = [{k: t[k] for k in ("open_time", "close_time", "open_price", "close_price", "direction", "pnl")}
              for t in get_trades(conn) if t["symbol"] in (meta["symbol"], code)
              and t.get("open_price") is not None and t.get("close_price") is not None]
    now = datetime.now(timezone.utc)
    from src.ingest import resample as RS
    return jsonify({"code": code, "name": meta["name"], "digits": meta["digits"], "tf": tf, "trades": trades,
                    "candles": candles, "overlays": overlays, "levels": levels, "plan": plan,
                    "bias": rep["bias"] if rep else None,
                    # the chart's bar-close countdown runs on the server's clock, not the browser's
                    "now": now.isoformat(timespec="seconds"), "tf_seconds": CHART_TF_SECONDS[tf],
                    "forming": bool(candles) and RS.forming(candles[-1], CHART_TF_SECONDS[tf], now)})


def _search_pages(settings: dict) -> list[dict]:
    out = [{"label": v[0].split(" — ")[0], "sub": v[1], "kind": "page", "href": v[2]} for v in PAGES.values()]
    out += [{"label": s["name"], "sub": f"Your strategy · {s['tf']} · open & backtest", "kind": "strategy",
             "href": f"/strategies?s=my:{s['id']}"} for s in _my_strategy_names(settings)]
    out += [{"label": v[0], "sub": v[1], "kind": "page", "href": h} for h, v in
            (("/trades", SUBPAGES["trades"]), ("/mistakes", SUBPAGES["mistakes"]),
             ("/backtests", SUBPAGES["backtests"]), ("/pnl-calendar", SUBPAGES["pnl"]))]
    out += [{"label": "Multi-chart", "sub": "2 or 4 charts, linked timeframe and crosshair", "kind": "page", "href": "/charts/mtf"},
            {"label": "All markets", "sub": "Every Deriv market, your lists", "kind": "page", "href": "/markets"}]
    return out


@app.route("/api/search")
def api_search():
    """Command palette search over every market in the catalogue (95), pages and your strategies, ranked
    (src/dashboard/search.py). `recent` is the browser's own list of markets you opened, newest first."""
    from src.analyst import config as C
    from src.dashboard import search as SR
    conn = _conn()
    q = (request.args.get("q") or "").strip()[:40]
    if not q:
        return jsonify({"results": []})
    settings = get_settings(conn)
    favs = set(watchlist_codes(settings)) | set(C.base_watchlist(settings))
    recents = [c.strip().upper() for c in (request.args.get("recent") or "").split(",") if c.strip()][:12]
    quoted = {c for c, r in get_quotes(conn).items() if r.get("price")}
    return jsonify({"results": SR.rank(q, C.catalog(), _search_pages(settings), favs, recents, quoted)})


@app.route("/api/checklist/<code>")
def api_checklist(code):
    """Gold/silver entry-model checklists on finished 15m candles (src/analyst/checklist.py). Informational only."""
    from src.analyst import checklist as CK
    code = code.upper()
    meta = by_code().get(code)
    if not meta:
        return jsonify({"error": "unknown instrument"}), 404
    if code not in CK.MARKETS:
        return jsonify(CK.build(code, []))
    try:
        c15 = _chart_candles(_conn(), meta, "M15", 400)
    except Exception as e:
        return jsonify({"error": f"Couldn't fetch 15m candles: {e}"}), 502
    return jsonify(CK.build(code, c15))


@app.route("/api/size", methods=["POST"])
def api_size():
    """The chart's position tool: lots, money at risk and net reward:risk for a drawn scenario. Display only: there is
    no order path anywhere (ADR-001); this reads the broker's contract details, your equity and the live spread."""
    from src.analyst import guardrails as GR, plan_tool as PT
    if not request.is_json:
        return jsonify({"error": "JSON required"}), 415
    b = request.get_json() or {}
    code = str(b.get("code") or "").upper()
    meta = by_code().get(code)
    if not meta:
        return jsonify({"error": "unknown instrument"}), 404
    conn = _conn()
    settings = get_settings(conn)
    acct = kv_get(conn, "account", {}) or {}
    spec = (kv_get(conn, "symbol_specs", {}) or {}).get(code)
    q = get_quotes(conn).get(code) or {}
    # a feed that sends one price (Deriv's public ticks) has bid == ask: that is "spread unknown", not a zero spread
    spread = (q["ask"] - q["bid"]) if q.get("ask") is not None and q.get("bid") is not None and q["ask"] > q["bid"] else None
    sc = PT.scenario(str(b.get("direction") or ""), b.get("entry"), b.get("stop"), b.get("tp"), spec=spec,
                     equity=acct.get("equity"), free_margin=acct.get("free_margin"), risk_pct=settings.get("risk_pct", 1.0),
                     max_risk_pct=settings.get("max_risk_pct", 3.0), spread=spread, digits=meta.get("digits", 2))
    if sc.get("error"):
        return jsonify({"error": sc["error"]}), 400
    sw = GR.spread_warning(spread, sc["stop_distance"], settings)
    if sw and not any("spread" in w for w in sc["warnings"]):
        sc["warnings"].append(sw.lower())
    from src.store import accounts as AC
    reg = AC.registry(conn)
    gs = GR.status(settings, get_trades(conn), kv_get(conn, "positions", []) or [], None if AC.is_demo(acct) else acct.get("equity"),
                   lambda a: AC.kind(reg, a) == "demo")
    text = PT.describe(sc, meta.get("digits", 2))
    if gs["warnings"]:
        text["html"] += " " + " ".join(f"⚠ {w['text']}" for w in gs["warnings"])
    return jsonify({**sc, **text, "guardrails": gs})


@app.route("/api/replay-practice", methods=["GET", "POST"])
def api_replay_practice():
    """K13-a: practice trades from replay mode. Stored apart (kv replay_practice) and labelled practice: they never
    enter the journal, your stats, the playbook or any evidence."""
    conn = _conn()
    rows = kv_get(conn, "replay_practice", []) or []
    if request.method == "POST":
        if not request.is_json:
            return jsonify({"ok": False, "message": "JSON required"}), 415
        b = request.get_json() or {}
        try:
            row = {"label": "practice", "code": str(b["code"]).upper()[:20], "tf": str(b.get("tf") or "")[:4],
                   "direction": "buy" if b.get("direction") == "buy" else "sell", "entry": float(b["entry"]), "stop": float(b["stop"]),
                   "tp": float(b["tp"]), "entered_at": str(b.get("entered_at") or "")[:40], "exit_at": str(b.get("exit_at") or "")[:40],
                   "r": max(-5.0, min(5.0, float(b["r"]))), "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        except (KeyError, TypeError, ValueError):
            return jsonify({"ok": False, "message": "incomplete practice trade"}), 400
        rows = (rows + [row])[-500:]
        kv_set(conn, "replay_practice", rows)
    rs = [x["r"] for x in rows]
    return jsonify({"ok": True, "summary": {"n": len(rs), "avg_r": (sum(rs) / len(rs)) if rs else 0.0,
                                            "wins": sum(1 for x in rs if x > 0), "label": "practice"}, "recent": rows[-10:]})


@app.route("/api/line-alerts", methods=["GET", "POST"])
def api_line_alerts():
    """K13-b: your own price-line alerts. Informational only: never a plan, a decision or an order."""
    from src.analyst import line_alerts as LA
    conn = _conn()
    if request.method == "GET":
        return jsonify({"alerts": LA.listing(conn, request.args.get("code"))})
    if not request.is_json:
        return jsonify({"ok": False, "message": "JSON required"}), 415
    b = request.get_json() or {}
    if b.get("action") == "remove":
        return jsonify({"ok": LA.remove(conn, str(b.get("id") or ""))})
    code = str(b.get("code") or "").upper()
    if code not in by_code():
        return jsonify({"ok": False, "message": "unknown instrument"}), 400
    try:
        a = LA.add(conn, code, b.get("price"), b.get("kind") or "touch", b.get("tf") or "M15", b.get("hours") or 24,
                   b.get("note") or "", current=(get_quotes(conn).get(code) or {}).get("price"))
    except (TypeError, ValueError) as e:
        return jsonify({"ok": False, "message": str(e)}), 400
    return jsonify({"ok": True, "alert": a})


@app.route("/api/drawings", methods=["GET", "POST"])
def api_drawings():
    conn = _conn()
    store = kv_get(conn, "drawings", {}) or {}
    if request.method == "POST":
        body = request.get_json(force=True) or {}
        code = (body.get("code") or "").upper()
        if code in by_code():
            ok_types = {"h", "t", "seg", "ray", "ext", "hray", "v", "rect", "fib", "measure", "text", "long", "short"}
            clean = []
            for d in (body.get("drawings") or [])[:300]:
                if not isinstance(d, dict) or d.get("type") not in ok_types:
                    continue
                pts = [{"t": str(p.get("t"))[:40], "p": float(p.get("p"))} for p in (d.get("pts") or [])[:3]
                       if isinstance(p, dict) and p.get("p") is not None]
                item = {"type": d["type"], "color": str(d.get("color") or "#5ac8fa")[:16]}
                if pts:
                    item["pts"] = pts
                for k in ("price", "p1", "p2", "tp"):
                    if d.get(k) is not None:
                        item[k] = float(d[k])
                for k in ("t1", "t2"):
                    if d.get(k):
                        item[k] = str(d[k])[:40]
                if d.get("text"):
                    item["text"] = str(d["text"])[:200]
                clean.append(item)
            store[code] = clean
            kv_set(conn, "drawings", store)
        return jsonify({"ok": True})
    return jsonify({"drawings": store.get((request.args.get("code") or "").upper(), [])})


@app.route("/api/chart-templates", methods=["GET", "POST"])
def api_chart_templates():
    conn = _conn()
    store = kv_get(conn, "chart_templates", {"templates": {}, "default": None}) or {"templates": {}, "default": None}
    if not store.get("seeded_bc"):
        store["templates"].setdefault("Boom/Crash (yours)", [
            {"type": "ema", "params": {"period": 14}, "color": "#2f6bff"},
            {"type": "ema", "params": {"period": 50}, "color": "#ff453a"},
            {"type": "zone", "params": {"ema": 10, "lookback": 200}, "color": "#ff6b4a"}])
        store["seeded_bc"] = True
        kv_set(conn, "chart_templates", store)
    if request.method == "POST":
        body = request.get_json(force=True) or {}
        name = (body.get("name") or "").strip()[:40]
        if body.get("action") == "save" and name:
            store["templates"][name] = [{"type": i.get("type"), "params": i.get("params") or {}, "color": i.get("color") or "#9bd35a"}
                                        for i in (body.get("indicators") or [])[:12]]
        elif body.get("action") == "delete":
            store["templates"].pop(name, None)
            if store.get("default") == name:
                store["default"] = None
        elif body.get("action") == "default" and name in store["templates"]:
            store["default"] = name
        kv_set(conn, "chart_templates", store)
    return jsonify(store)


def _platform_ctx(conn, question):
    from src.analyst import knowledge
    try:
        return knowledge.platform(conn, question)
    except Exception as e:
        print(f"platform context failed: {e}", file=sys.stderr)
        return {}


def _growth_ctx(conn) -> dict:
    from src.analyst import growth
    try:
        return growth.context_for_llm(conn)
    except Exception as e:
        print(f"growth context failed: {e}", file=sys.stderr)
        return {}


def _levels_chat(c: dict) -> str:
    from src.governance.presentation import levels_for_chat
    return levels_for_chat(c)


def _decision_packet(d: dict | None) -> dict:
    """What the chat may say about eligibility: the deterministic decision, never its own judgement."""
    if not d:
        from src.governance.presentation import LEVELS_POLICY
        return {"status": "NOT_CHECKED", "meaning": "not checked against the live gates: treat as watch only",
                "levels_policy": LEVELS_POLICY}
    from src.governance.presentation import LEVELS_POLICY
    return {"status": d.get("status"), "label": d.get("label"), "eligible_for_live_review": bool(d.get("actionable")),
            "levels_policy": None if d.get("actionable") else LEVELS_POLICY,
            "reasons": [r.get("message") for r in (d.get("reasons") or [])][:6], "evaluated_at": d.get("evaluated_at"),
            "expires_at": d.get("expires_at"), "policy_version": d.get("policy_version")}


def _chat_context(conn, question: str | None = None) -> dict:
    trades = get_trades(conn)
    acct = D.account_state(conn, trades)
    q = D.quant_stats(trades, acct["balance"])
    pos = D.enrich_positions(conn, acct["positions"], acct["equity"])
    rm = D.risk_model(conn, acct, pos)
    reps = D.watched_analyses(conn)
    flags = get_flags(conn)
    fc: dict[str, int] = defaultdict(int)
    for f in flags:
        fc[f["rule_id"]] += 1
    return {
        "now_utc": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "account": {k: acct.get(k) for k in ("equity", "balance", "open_pl", "day_pl", "drawdown_pct", "free_margin")},
        "risk": {"open_risk_usd": rm["total_risk"], "heat_pct": rm["heat"], "corr_adjusted_heat_pct": rm["heat_adj"],
                 "risk_score": rm["score"], "positions_without_stop": [p["code"] for p in rm["uncapped"]],
                 "daily_loss_limit_usd": rm["loss_limit"], "daily_loss_used_usd": rm["loss_used"]},
        "open_positions": [{k: p.get(k) for k in ("code", "direction", "volume", "open_price", "current_price",
                                                   "stop_loss", "take_profit", "pnl", "risk_pct", "dur")} | {"kora_view": (p.get("kora") or {}).get("text")}
                           for p in pos],
        "performance": {k: q.get(k) for k in ("trades", "win_rate", "pf", "avg_win", "avg_loss", "expectancy_r",
                                               "expectancy_usd", "max_dd_pct", "sharpe", "sortino", "avg_hold", "net")},
        "strategies_by_tag": D.strategy_rows(trades)[:6],
        "rule_violations": dict(fc),
        "recent_trades": [{k: t.get(k) for k in ("symbol", "direction", "open_time", "close_time", "pnl", "setup", "emotion", "notes")}
                          for t in trades[-10:]],
        "kora_analysis": {code: {"price": r["price"], "bias": r["bias"], "confidence": r["confidence"],
                                 "regime": r["regime"]["primary"], "verdict": r["verdict"],
                                 "decision": _decision_packet(r.get("decision")),
                                 "setups": [{k: c[k] for k in ("title", "confidence", "grade", "confluence", "against", "invalidation")}
                                            | {"levels_text": _levels_chat(c)}
                                            | {"track_record": c["calibration"]["note"], "decision": _decision_packet(c.get("decision"))}
                                            for c in r["candidates"][:2]],
                                 "event_risk": (r["fundamentals"].get("event_risk") or {}).get("text"),
                                 "fundamental_notes": r["fundamentals"].get("notes", [])[:3],
                                 "analysed_at": r["_created_at"]}
                          for code, r in reps.items()},
        "recent_decisions": [f"{d['created_at'][:16]} {d['action']}: {d['explanation'][:220]}" for d in list_decisions(conn, 8)],
        **_growth_ctx(conn),
        "platform": _platform_ctx(conn, question),
    }


def _trade_context(conn, trade_id: str):
    """Trade + its price path + Kora's view at entry + similar trades - the coach's raw material."""
    t = next((x for x in get_trades(conn) if x["id"] == trade_id), None)
    if not t:
        return None, None, None, None, None
    s2c = D.symbol_to_code()
    code = s2c.get(t["symbol"])
    chart = get_trade_charts(conn).get(trade_id)
    candles = (chart or {}).get("candles")
    if not candles and code:
        try:   # no snapshot stored: use recent candles if the trade is inside them
            candles = _chart_candles(conn, by_code()[code], "M15", 3000)
            if not candles or candles[0]["time"] > t["open_time"][:19]:
                candles = None
        except Exception:
            candles = None
    note, align = None, None
    if code:
        opened = D.parse_dt(t["open_time"])
        near = analyses_between(conn, code, (opened - timedelta(hours=6)).isoformat(), opened.isoformat())
        if near:
            rep = near[0]
            want = "long" if t["direction"] == "buy" else "short"
            cand = next((c for c in rep["candidates"] if c["direction"] == want), None)
            if cand:
                align, note = "aligned", f"{cand['setup_name']} {want} live (score {cand['confidence']}): {cand['levels_text']}"
            elif rep["bias"] != "Neutral" and (rep["bias"] == "Bullish") != (want == "long"):
                align, note = "against", f"Kora's bias was {rep['bias'].lower()} (conviction {rep['confidence']}), no {want} setup"
            else:
                align, note = "discretionary", f"No {want} setup; bias {rep['bias'].lower()}, regime {rep['regime']['primary'].lower()}"
    similar = [x for x in get_trades(conn) if x["symbol"] == t["symbol"] and x["direction"] == t["direction"] and x["id"] != trade_id]
    return t, candles, note, align, similar


@app.route("/api/trade-review", methods=["POST"])
def api_trade_review():
    from src.analyst import coach, memory
    conn = _conn()
    body = request.get_json(force=True) or {}
    t, candles, note, align, similar = _trade_context(conn, body.get("trade_id") or "")
    if not t:
        return jsonify({"ok": False, "message": "Trade not found"}), 404
    mem = memory.lessons(conn)
    rv = coach.review(t, candles, note, similar, mem, align)
    from src.analyst import growth
    flags = growth.trade_flags(t, get_trades(conn))
    from src.analyst import journal as JR
    jd = JR.details(t)
    if jd:   # what you wrote in the journal sheet - Kora reviews it with you
        rv["journal_sheet"] = {k: jd.get(k) for k in ("bias", "timeframe", "confidence", "setup_valid", "followed_rules", "impulses",
                                                      "lesson", "mistake", "improvement")} | {"emotion": t.get("emotion"), "setup": t.get("setup")}
        if jd.get("followed_rules") is False:
            flags.append("You marked that you broke your rules on this trade" + (" - and it still won, which is the dangerous kind of lesson." if t["pnl"] > 0 else "."))
        if jd.get("setup_valid") is False:
            flags.append("You marked the setup as invalid: this trade shouldn't have been taken.")
        for i in jd.get("impulses") or []:
            flags.append(f"You flagged {i} on this trade.")
        if jd.get("confidence") and jd["confidence"] >= 8 and t["pnl"] < 0:
            flags.append(f"Confidence {jd['confidence']}/10 on a loser: check whether high confidence is making you size up or skip confirmation.")
    if flags:
        rv["habits"] = flags
        rv["improve"] = [f"Habit: {f}" for f in flags] + list(rv.get("improve") or [])
    rv["axes"] = coach.separate(rv, t)          # K11-a: decision quality, process adherence and market outcome, apart
    q = (body.get("question") or "").strip()
    text = coach.answer_question(rv, q) if q else coach.as_text(rv)
    used_llm = False
    if body.get("enrich") and llm.available():      # phase 2: Claude writes it from the same facts
        rich = llm.coach(rv, q or None, mem, body.get("history") or [])
        if rich:
            text, used_llm = rich, True
    if not body.get("enrich"):
        return jsonify({"ok": True, "review": rv, "text": text, "llm": False, "enrich": llm.available()})
    return jsonify({"ok": True, "review": rv, "text": text, "llm": used_llm,
                    "chart": {"candles": candles, "code": D.symbol_to_code().get(t["symbol"])} if body.get("with_chart") else None})


@app.route("/api/trade-review/save", methods=["POST"])
def api_trade_review_save():
    from src.analyst import memory
    from src.store.db import save_kora_review
    conn = _conn()
    body = request.get_json(force=True) or {}
    tid = body.get("trade_id") or ""
    if body.get("delete"):
        save_kora_review(conn, tid, None)
        return jsonify({"ok": True, "message": "Kora's review removed from this entry"})
    rv = body.get("review") or {}
    text = (body.get("text") or "").strip()
    if not text:
        return jsonify({"ok": False, "message": "Nothing to save"}), 400
    save_kora_review(conn, tid, json.dumps({"text": text[:6000], "grade": rv.get("grade"), "at": datetime.now(timezone.utc).isoformat(timespec="minutes"),
                                            "lessons": rv.get("lessons") or []}))
    new = list(rv.get("lessons") or [])
    if llm.available():
        new += llm.distill(rv, memory.lessons(conn, 30))
    memory.add(conn, new, source=tid)
    return jsonify({"ok": True, "message": "Saved to your journal" + (f" - Kora learned {len(set(new))} lesson(s)" if new else "")})


@app.route("/api/kora/memory", methods=["GET", "POST"])
def api_kora_memory():
    from src.analyst import memory
    conn = _conn()
    if request.method == "POST":
        body = request.get_json(force=True) or {}
        if body.get("remove"):
            memory.remove(conn, body["remove"])
        if body.get("add"):
            memory.add(conn, [body["add"]], source="you")
    return jsonify({"lessons": memory.lessons(conn, 30)})


@app.route("/api/kora/ask", methods=["POST"])
def api_kora_ask():
    """Kora on the chart: questions, boxed areas, concept lessons - with annotations to draw."""
    from src.analyst import memory, tutor
    conn = _conn()
    body = request.get_json(force=True) or {}
    code = (body.get("code") or "").upper()
    meta = by_code().get(code)
    if not meta:
        return jsonify({"ok": False, "text": "Unknown instrument."}), 400
    tf = body.get("tf") or "M15"
    try:
        candles = _chart_candles(conn, meta, tf, int(body.get("count") or 1500))
    except Exception as e:
        return jsonify({"ok": False, "text": f"I couldn't load candles: {e}"}), 502
    rep = latest_analyses(conn).get(code)
    enrich = bool(body.get("enrich"))
    from src.analyst import growth
    q = body.get("question") or ""
    if not enrich and q:
        growth.log_question(conn, q, growth.topic_of(q))
    from src.analyst import knowledge
    if knowledge.wants_ltf(q) and not body.get("region"):
        from src.analyst import ltf
        text = ltf.text(code)
        if enrich and llm.available():
            rich = llm.tutor(q, {"kora_draft": text, "lower_timeframes": ltf.read(code)}, body.get("history") or [])
            return jsonify({"ok": True, "text": rich or text, "llm": bool(rich)})
        return jsonify({"ok": True, "text": text, "annotations": [], "followups": ["What's your plan here?", "Mark the key levels", "Is M5 aligned with H4?"],
                        "plan": False, "enrich": llm.available()})
    if re.search(r"\b(habit|how am i doing|improv|kaizen|better|weakness|mistake|my trading|focus today|advice|advise)", q.lower()) and not body.get("region"):
        text = _habits_answer(conn)
        if enrich and llm.available():
            rich = llm.tutor(q, {"kora_draft": text, **_growth_ctx(conn)}, body.get("history") or [])
            return jsonify({"ok": True, "text": rich or text, "llm": bool(rich)})
        return jsonify({"ok": True, "text": text, "annotations": [], "followups": ["What should I focus on today?", "What's my best session?", "Show me your plan"],
                        "plan": False, "enrich": llm.available()})
    out = tutor.answer(body.get("question") or "", code, tf, candles, rep, meta.get("digits", 2), body.get("region"),
                       body.get("history") or [], memory.lessons(conn, 8), use_llm=enrich)
    out.pop("facts", None)
    if enrich:   # phase 2: only the richer text
        return jsonify({"ok": True, "text": out["text"], "llm": bool(out.get("llm"))})
    # phase 1: Kora's instant offline answer; the page then asks for the Claude version
    return jsonify({"ok": True, **out, "enrich": llm.available()})


def _habits_answer(conn) -> str:
    from src.analyst import growth
    trades = get_trades(conn)
    adv = growth.advice_lines(conn, trades)
    prof = growth.profile(conn, trades)
    parts = []
    if adv["focus"]:
        parts.append(f"Today's 1% focus: {adv['focus']}")
    if adv["yesterday"]:
        parts.append(adv["yesterday"] + ".")
    if prof["leaks"]:
        parts.append("Straight talk - your biggest leak: " + prof["leaks"][0]["text"])
    parts += adv["learned"][:2]
    return " ".join(parts) or "Not enough history yet to judge your habits honestly - keep journaling and I'll start calling them out."


@app.route("/api/chat", methods=["POST"])
def api_chat():
    body = request.get_json(force=True) or {}
    history = body.get("history") or []
    if not llm.available():
        return jsonify({"text": "Ask Kora needs an Anthropic API key - add ANTHROPIC_API_KEY to .env and restart the dashboard."})
    q = next((m.get("text") for m in reversed(history) if m.get("role") == "user"), "")
    return jsonify({"text": llm.chat(_chat_context(_conn(), q), history)})


@app.route("/api/settings", methods=["POST"])
def api_settings():
    conn = _conn()
    body = request.get_json(force=True) or {}
    cur = kv_get(conn, "settings", {}) or {}
    allowed = set(DEFAULT_SETTINGS)
    for k, v in body.items():
        if k not in allowed:
            continue
        if k == "brief" and isinstance(v, dict):
            import re
            times = [t.strip() for t in (v.get("times") or []) if re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", t.strip())]
            cur["brief"] = {"enabled": bool(v.get("enabled", True)), "times": sorted(set(times))[:6],
                            "weekdays_only": bool(v.get("weekdays_only"))}
        elif k == "notify" and isinstance(v, dict):
            nn = cur.setdefault("notify", {})
            for kk, vv in v.items():
                if kk in ("quiet_start", "quiet_end") and re.fullmatch(r"\d{1,2}:\d{2}", str(vv)):
                    nn[kk] = str(vv)
                elif kk in ("max_setups_day", "cooldown_hours"):
                    nn[kk] = max(1, min(48, int(vv)))
                else:
                    nn[kk] = bool(vv)
        elif k in ("research_live", "learn_from_demo", "growth_mode", "readiness_checklist"):
            cur[k] = bool(v)
        elif k == "rest_days" and isinstance(v, list):
            cur[k] = sorted({int(d) for d in v if str(d).isdigit() and 0 <= int(d) <= 6})
        elif k == "evening" and isinstance(v, dict):
            ev = cur.setdefault("evening", {"enabled": True, "time": "20:00"})
            if "enabled" in v:
                ev["enabled"] = bool(v["enabled"])
            if re.fullmatch(r"\d{1,2}:\d{2}", str(v.get("time", ""))):
                ev["time"] = str(v["time"])
        elif k == "auto_tune":
            cur[k] = bool(v)
        elif k in ("risk_pct", "max_risk_pct"):
            cur[k] = max(0.05, min(20.0, float(v)))
        elif k == "min_rr":
            cur[k] = max(1.0, min(5.0, float(v)))
        elif k == "appetite" and v in ("bold", "balanced", "careful"):
            cur[k] = v
        elif k in ("interval_minutes", "alert_threshold"):
            cur[k] = max(1 if k == "interval_minutes" else 0, min(240 if k == "interval_minutes" else 100, int(v)))
        elif k == "setups_off" and isinstance(v, dict):
            from src.analyst.setups import SETUP_NAMES
            cur[k] = {c: [x for x in lst if x in SETUP_NAMES] for c, lst in v.items() if c in by_code()}
        elif k == "watchlist":
            cur[k] = [c for c in v if c in by_code()]
        elif k == "research_universe" and isinstance(v, list):
            cur[k] = [c for c in dict.fromkeys(str(x).upper() for x in v) if c in by_code()][:30]
        elif k == "guardrails" and isinstance(v, dict):
            from src.analyst import guardrails as GR
            cur["guardrails"] = GR.settings_of({"guardrails": {**(cur.get("guardrails") or {}), **v}})
        elif k == "llm_budget" and isinstance(v, dict):
            lb = cur.setdefault("llm_budget", dict(DEFAULT_SETTINGS["llm_budget"]))
            for kk, lo, hi in (("daily_tokens", 10_000, 5_000_000), ("monthly_tokens", 100_000, 100_000_000), ("daily_calls", 10, 5000)):
                if kk in v:
                    lb[kk] = max(lo, min(hi, int(v[kk])))
        elif k == "atlas" and isinstance(v, dict):
            import re as _re
            at = {**DEFAULT_SETTINGS["atlas"], **(cur.get("atlas") or {})}
            for kk in ("enabled", "review_setups", "daily_review", "weekly_council", "research_critique"):
                if kk in v:
                    at[kk] = bool(v[kk])
            if "monthly_usd" in v:
                at["monthly_usd"] = round(max(0.0, min(50.0, float(v["monthly_usd"]))), 2)
            if "daily_usd" in v:
                at["daily_usd"] = round(max(0.0, min(at["monthly_usd"], float(v["daily_usd"]))), 3)
            if "sample_per_day" in v:
                at["sample_per_day"] = max(0, min(20, int(v["sample_per_day"])))
            if "reject_sample_rate" in v:
                at["reject_sample_rate"] = round(max(0.0, min(0.5, float(v["reject_sample_rate"]))), 3)
            if "reject_max_day" in v:
                at["reject_max_day"] = max(0, min(20, int(v["reject_max_day"])))
            for kk in ("daily_time", "weekly_time"):
                if kk in v and _re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(v[kk])):
                    at[kk] = str(v[kk])
            if "model" in v:
                m = str(v["model"] or "").strip().lower()
                at["model"] = m if _re.fullmatch(r"[a-z0-9][a-z0-9.\-]{1,40}", m) else None
            cur["atlas"] = at          # "mode" is never set here: /api/atlas/mode needs a reason and is audited
        elif k == "autopilot" and isinstance(v, dict):
            ap = {**DEFAULT_SETTINGS["autopilot"], **(cur.get("autopilot") or {})}
            for kk in ("enabled", "auto_promote"):
                if kk in v:
                    ap[kk] = bool(v[kk])
            if "budget_minutes" in v:
                ap["budget_minutes"] = max(2, min(60, int(v["budget_minutes"])))
            if "every_hours" in v:
                ap["every_hours"] = max(3, min(168, int(v["every_hours"])))
            cur[k] = ap
        else:
            cur[k] = v
    kv_set(conn, "settings", cur)
    return jsonify({"ok": True, "settings": get_settings(conn)})


@app.route("/api/watchlist", methods=["POST"])
def api_watchlist():
    """add / remove a code, reorder, or add / delete a custom instrument."""
    from src.analyst.config import watchlist_codes
    conn = _conn()
    body = request.get_json(force=True) or {}
    cur = kv_get(conn, "settings", {}) or {}
    s = get_settings(conn)
    wl = watchlist_codes(s)
    act, code = body.get("action"), (body.get("code") or "").upper().strip()
    if act == "add_custom":
        sym = (body.get("symbol") or "").strip()
        if not code or not sym:
            return jsonify({"ok": False, "message": "Give the instrument a short code and its exact MT5 symbol name."}), 400
        if code in by_code():
            return jsonify({"ok": False, "message": f"{code} already exists."}), 400
        custom = [c for c in s.get("custom_instruments", []) if c.get("code") != code]
        custom.append({"code": code, "symbol": sym, "name": body.get("name") or sym,
                       "deriv_symbol": (body.get("deriv_symbol") or "").strip() or None,
                       "kind": body.get("kind") or "Custom", "digits": int(body.get("digits") or 2),
                       "currencies": [x.strip().upper() for x in (body.get("currencies") or "").split(",") if x.strip()]})
        cur["custom_instruments"] = custom
        act = "add"
    elif act == "delete_custom":
        cur["custom_instruments"] = [c for c in s.get("custom_instruments", []) if c.get("code") != code]
        act = "remove"
    if act == "add" and code not in wl:
        wl.append(code)
    elif act == "remove":
        wl = [c for c in wl if c != code]
    elif act == "set" and isinstance(body.get("codes"), list):
        wl = [c for c in body["codes"] if c in by_code()]
    from src.analyst.config import active_list
    name = active_list(s)
    if name:                     # the star edits whichever list Kora is scanning
        cur["market_lists"] = {**(s.get("market_lists") or {}), name: wl}
    else:
        cur["watchlist"] = wl
    kv_set(conn, "settings", cur)
    return jsonify({"ok": True, "watchlist": wl, "list": name or "Watchlist"})


@app.route("/api/lists", methods=["POST"])
def api_lists():
    """Saved market lists: save (name + codes), delete, or use (Kora scans and alerts on that list; name empty or
    "Watchlist" = back to the Watchlist). Lists only choose what Kora analyses: every market stays chartable."""
    from src.analyst.config import active_list, base_watchlist
    conn = _conn()
    body = request.get_json(force=True) or {}
    cur = kv_get(conn, "settings", {}) or {}
    s = get_settings(conn)
    lists = dict(s.get("market_lists") or {})
    act, name = body.get("action"), (body.get("name") or "").strip()[:40]
    known = by_code()
    if act == "save":
        if not name or name.lower() == "watchlist":
            return jsonify({"ok": False, "message": "Give the list a name (not 'Watchlist')."}), 400
        codes = body.get("codes")
        codes = [c.upper() for c in codes if c.upper() in known] if isinstance(codes, list) else base_watchlist(s)
        lists[name] = list(dict.fromkeys(codes))
    elif act == "delete":
        lists.pop(name, None)
        if cur.get("scan_list") == name:
            cur["scan_list"] = None
    elif act == "toggle":            # ★ on the Markets page: add or remove one market from the named list
        code = (body.get("code") or "").upper()
        if code not in known:
            return jsonify({"ok": False, "message": f"Unknown market {code}."}), 404
        if not name or name.lower() == "watchlist":
            wl = base_watchlist(s)
            cur["watchlist"] = [c for c in wl if c != code] if code in wl else wl + [code]
        elif name in lists:
            lists[name] = [c for c in lists[name] if c != code] if code in lists[name] else lists[name] + [code]
        else:
            return jsonify({"ok": False, "message": f"No list called {name}."}), 404
    elif act == "use":
        if name and name.lower() != "watchlist" and name not in lists:
            return jsonify({"ok": False, "message": f"No list called {name}."}), 404
        cur["scan_list"] = None if not name or name.lower() == "watchlist" else name
    else:
        return jsonify({"ok": False, "message": "Unknown action."}), 400
    cur["market_lists"] = lists
    kv_set(conn, "settings", cur)
    s = get_settings(conn)
    return jsonify({"ok": True, "lists": s.get("market_lists") or {}, "watchlist": base_watchlist(s),
                    "active": active_list(s) or "Watchlist"})


_DEPTH: dict = {}


def _history_depth() -> dict:
    """code -> days of H1 history in the local candle store (any feed); cached for a minute."""
    if _DEPTH.get("at", 0) > time.time() - 60:
        return _DEPTH["by"]
    from src.store import candles as CS
    by: dict = {}
    try:
        for st in CS.stats():
            if st["tf"] != "H1" or not st["from"]:
                continue
            days = (datetime.fromisoformat(st["to"]) - datetime.fromisoformat(st["from"])).total_seconds() / 86400
            by[st["code"]] = max(by.get(st["code"], 0), round(days))
    except Exception:
        pass
    _DEPTH.update(at=time.time(), by=by)
    return by


MARKET_ORDER = ["Forex", "Metals", "Indices", "Crypto", "Synthetics", "Custom"]


@app.route("/markets")
def markets_page():
    """M1: every market Deriv offers, grouped, searchable. Charts and history work for all of them; the list you pick
    here is what Kora scans and alerts on."""
    from src.analyst.config import active_list, base_watchlist, catalog
    conn = _conn()
    s = get_settings(conn)
    lists = s.get("market_lists") or {}
    using = active_list(s) or "Watchlist"
    editing = request.args.get("list") or using
    if editing != "Watchlist" and editing not in lists:
        editing = "Watchlist"
    members = set(base_watchlist(s) if editing == "Watchlist" else lists.get(editing) or [])
    board = kv_get(conn, "market_board", {}) or {}
    quotes = get_quotes(conn)
    depth = _history_depth()
    groups: dict = {}
    for m in catalog(s):
        q = quotes.get(m["code"]) or {}
        b = board.get(m["code"]) or {}
        groups.setdefault((m.get("kind") or "Custom", m.get("group") or m.get("kind") or "Other"), []).append({
            "code": m["code"], "name": m.get("name") or m["code"], "in": m["code"] in members, "added": bool(m.get("auto")),
            "price": q.get("price") if q.get("price") is not None else b.get("close"), "live": q.get("price") is not None,
            "change": b.get("change_pct"), "bar": (b.get("bar") or "")[:10], "days": depth.get(m["code"]), "digits": m.get("digits", 2)})
    order = sorted(groups, key=lambda k: (MARKET_ORDER.index(k[0]) if k[0] in MARKET_ORDER else 99, k[1]))
    sweep = kv_get(conn, "deriv_catalog") or {}
    return render_template("markets.html", active="markets", groups=[(k, groups[k]) for k in order], lists=lists,
                           using=using, editing=editing, n_total=sum(len(v) for v in groups.values()),
                           n_history=sum(1 for v in groups.values() for r in v if r["days"]),
                           catalog_at=(sweep.get("at") or "")[:16].replace("T", " "),
                           history_on=s.get("all_markets_history", True))


@app.route("/api/annotate", methods=["POST"])
def api_annotate():
    """Inline journal edits: setup, emotion, notes, planned risk."""
    body = request.get_json(force=True) or {}
    tid = body.get("trade_id")
    conn = _conn()
    t = get_trade(conn, tid) if tid else None
    if not t:
        return jsonify({"ok": False, "message": "Trade not found."}), 404
    risk = body.get("risk_amount", t.get("risk_amount"))
    try:
        risk = float(risk) if risk not in (None, "") else None
    except (TypeError, ValueError):
        return jsonify({"ok": False, "message": "Risk must be a number."}), 400
    upsert_annotation(conn, tid, setup=(body.get("setup", t.get("setup")) or None),
                      emotion=(body.get("emotion", t.get("emotion")) or None),
                      notes=(body.get("notes", t.get("notes")) or None), risk_amount=risk)
    if isinstance(body.get("details"), dict):
        from src.analyst import journal as JR
        from src.store.db import save_details
        cur = JR.details(t)
        cur.update(JR.clean(body["details"]))
        save_details(conn, tid, json.dumps(cur))
        # the lesson you write goes into Kora's memory, so she reminds you of it
        if cur.get("lesson") and cur["lesson"] != JR.details(t).get("lesson"):
            from src.analyst import memory
            memory.add(conn, [cur["lesson"]], source=tid)
    return jsonify({"ok": True})


SHOTS = ROOT / "data" / "journal_shots"


def _shot_name(tid: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", tid)[:80]


@app.route("/api/journal/shot", methods=["POST"])
def api_journal_shot():
    """Your own screenshot for a trade (PNG/JPEG/WebP, max 6 MB)."""
    tid = request.form.get("trade_id") or ""
    conn = _conn()
    t = get_trade(conn, tid)
    f = request.files.get("file")
    if not t or not f:
        return jsonify({"ok": False, "message": "Trade or file missing."}), 400
    data = f.read(6 * 1024 * 1024 + 1)
    if len(data) > 6 * 1024 * 1024:
        return jsonify({"ok": False, "message": "Image too large (6 MB max)."}), 400
    ext = "png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "jpg" if data[:3] == b"\xff\xd8\xff" else \
        "webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None
    if not ext:
        return jsonify({"ok": False, "message": "Use a PNG, JPEG or WebP image."}), 400
    SHOTS.mkdir(parents=True, exist_ok=True)
    name = f"{_shot_name(tid)}.{ext}"
    for old in SHOTS.glob(f"{_shot_name(tid)}.*"):
        old.unlink(missing_ok=True)
    (SHOTS / name).write_bytes(data)
    from src.analyst import journal as JR
    from src.store.db import save_details
    cur = JR.details(t)
    cur["screenshot"] = name
    save_details(conn, tid, json.dumps(cur))
    return jsonify({"ok": True, "url": f"/journal/shot/{name}"})


@app.route("/journal/shot/<name>")
def journal_shot(name):
    if not re.fullmatch(r"[A-Za-z0-9_-]+\.(png|jpg|webp)", name):
        return "Not found", 404
    from flask import send_from_directory
    return send_from_directory(SHOTS, name, max_age=86400)


@app.route("/api/agent", methods=["POST"])
def api_agent():
    conn = _conn()
    body = request.get_json(force=True) or {}
    ctl = kv_get(conn, "agent_control") or {"state": "RUNNING", "run_now": False}
    from src.store.db import add_decision
    if body.get("state") in ("RUNNING", "PAUSED", "STOPPED") and body["state"] != ctl["state"]:
        ctl["state"] = body["state"]
        expl = {"RUNNING": "Kora resumed: analysing every cycle and sending alerts.",
                "PAUSED": "Kora keeps analysing on schedule, but alerts are muted.",
                "STOPPED": "Analysis halted. The live price feed keeps running; no new breakdowns until resumed."}[ctl["state"]]
        add_decision(conn, f"{ {'RUNNING': 'RESUME', 'PAUSED': 'PAUSE', 'STOPPED': 'STOP'}[ctl['state']] } — manual override", "b",
                     "Operator command from the control center. " + expl)
    if body.get("run_now"):
        ctl["run_now"] = True
    kv_set(conn, "agent_control", ctl)
    return jsonify({"ok": True, "control": ctl, "service_online": D.feed_status(conn)["online"]})


@app.route("/api/brief", methods=["GET", "POST"])
def api_brief():
    """GET = preview the brief; POST = send it now to every channel."""
    from src.analyst import briefing
    text = briefing.build(_conn())
    if request.method == "GET":
        return jsonify({"text": text, "channels": notify.channels()})
    if not notify.channels():
        return jsonify({"ok": False, "message": "No channel configured yet - add Telegram, ntfy or email to .env (see Settings)."})
    ok, _ = briefing.send(_conn(), photo=lambda: briefing.focus_snapshot(_conn()))
    return jsonify({"ok": ok, "message": "Brief sent." if ok else "Send failed - check the dashboard window for the error."})


@app.route("/api/follow", methods=["POST"])
def api_follow():
    """Log what you did with a brief suggestion: {"id": "...", "action": "live" | "demo" | "skip"}."""
    from src.analyst import follow as FW
    body = request.get_json(silent=True) or {}
    r = FW.respond(_conn(), str(body.get("id", "")), str(body.get("action", "")))
    if not r:
        return jsonify({"ok": False, "message": "Unknown suggestion or action."}), 400
    return jsonify({"ok": True, "row": r, "message": f"Logged: {r['code']} - you {FW.LABEL[r['response']]}."})


@app.route("/api/llm/test", methods=["POST"])
def api_llm_test():
    ok, msg = llm.ping()
    return jsonify({"ok": ok, "message": msg})


@app.route("/api/evening", methods=["POST"])
def api_evening():
    """Preview or send the evening slot now: the night brief, or the weekly recap (Saturday, or {"kind": "weekly"})."""
    from src.analyst import briefing, evening
    conn = _conn()
    body = request.get_json(silent=True) or {}
    now = datetime.now().astimezone()
    kind = body.get("kind") or ("weekly" if now.weekday() == 5 else "night")
    text = briefing.build(conn, now, kind="weekly" if kind == "weekly" else "night", save=bool(body.get("send")))
    if (request.get_json(silent=True) or {}).get("send"):
        if not notify.channels():
            return jsonify({"ok": False, "message": "No channel configured.", "text": text})
        ok, text = briefing.send(conn, kind="weekly" if kind == "weekly" else "night", now=now, save=True)
        evening.store(conn, text)
        return jsonify({"ok": ok, "message": ("Weekly recap" if kind == "weekly" else "Night brief") + (" sent." if ok else ": send failed."), "text": text})
    return jsonify({"ok": True, "text": text})


@app.route("/api/notify-test", methods=["POST"])
def api_notify_test():
    if not notify.channels():
        return jsonify({"ok": False, "message": "No channel configured - set TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID or KORA_WEBHOOK_URL in .env."})
    from src.analyst import snapshot
    from src.store.db import latest_analyses
    reps = [r for r in latest_analyses(_conn()).values() if r.get("candidates")]
    if reps:   # show a real example: Kora's current best setup, as an alert would look
        rep = max(reps, key=lambda r: r["candidates"][0]["confidence"])
        cand = rep["candidates"][0]
        ok = notify.send("KORA · test alert\n" + notify.setup_message(rep, cand), "KORA · test alert",
                         html="🧪 <b>Test alert</b> - this is how setups will arrive:\n\n" + notify.setup_message_html(rep, cand),
                         photo=lambda: snapshot.photos_for(rep, cand, None, get_settings(_conn())))
    else:
        ok = notify.send("KORA · test alert — notifications are wired up. (Analysis only; Kora never trades.)",
                         html="🧪 <b>KORA · test alert</b> — notifications are wired up.\n<i>Analysis only; Kora never trades.</i>")
    return jsonify({"ok": ok, "message": "Test alert sent." if ok else "Send failed - check the dashboard log."})
