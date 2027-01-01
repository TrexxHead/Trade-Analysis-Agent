"""Jan 2027 platform pass: simpler navigation (Today is home), 'since you last looked', Market DNA,
DST-correct sessions and the small icon bundle."""
import json
import random
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.analyst import dna as DNA
from src.analyst.fundamentals import sessions
from src.dashboard import since as SN
from src.store.db import kv_set, save_analysis
from tests.test_today import _client

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc


# ---------------------------------------------------------------- navigation
def test_today_is_home_and_the_sidebar_is_shorter(tmp_path, monkeypatch):
    import src.dashboard.app as A
    c, conn = _client(tmp_path, monkeypatch)
    side = [k for _, keys in A.NAV_GROUPS for k in keys]
    assert side[0] == "today" and len(side) == 10 and "dashboard" not in A.PAGES
    home = c.get("/").get_data(as_text=True)
    assert "Eligible for review" in home and "td-bar" in home and 'id="since"' in home
    assert c.get("/today").status_code == 200                                # old address still works
    r = c.get("/dashboard")
    assert r.status_code == 301 and r.headers["Location"].endswith("/")
    # every page that left the sidebar is still one click away on its section's tab strip
    for key in ("markets", "calendar", "insights", "agents", "backtests", "lab", "governance", "analytics", "growth", "data", "knowledge"):
        assert any(key in keys for keys in A.TAB_SETS.values()), key
        assert c.get(A.PAGES[key][2]).status_code == 200, key
    scan = c.get("/scanner").get_data(as_text=True)
    assert 'href="/markets"' in scan and 'href="/calendar"' in scan           # Markets tab strip
    assert 'href="/growth"' in c.get("/positions").get_data(as_text=True)     # Growth sits with the journal now


def test_equity_curve_moved_to_analytics(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    now = datetime.now(UTC)
    kv_set(conn, "equity_history", [[(now - timedelta(hours=i)).isoformat(), 50 + i % 3] for i in range(12, 0, -1)])
    assert "Equity curve" in c.get("/analytics").get_data(as_text=True)


# ---------------------------------------------------------------- sessions follow daylight saving
def test_sessions_follow_each_citys_clock():
    def st(t):
        return {s["name"]: s for s in sessions(datetime.fromisoformat(t).replace(tzinfo=UTC))}
    winter, summer = st("2027-01-05T07:30:00"), st("2027-07-05T07:30:00")
    assert not winter["London"]["open"] and winter["London"]["state"] == "Opens 08:00"       # 08:00 GMT
    assert summer["London"]["open"] and summer["London"]["state"] == "Open · closes 16:00"    # 08:00 BST = 07:00 UTC
    assert st("2027-01-05T13:30:00")["New York"]["open"] and st("2027-07-05T12:30:00")["New York"]["open"]
    assert all(s["state"] == "Closed (weekend)" for s in st("2027-01-09T12:00:00").values())
    assert len(sessions()) == 4


# ---------------------------------------------------------------- since you last looked
def _rep(code, price, bias):
    return {"code": code, "price": price, "bias": bias, "candidates": []}


def test_since_lists_only_what_changed_in_the_window(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    now = datetime(2027, 1, 5, 12, tzinfo=UTC)
    t0 = now - timedelta(hours=10)
    conn.execute("INSERT INTO analyses (code, created_at, cycle_id, bias, report_json) VALUES ('XAUUSD', ?, 'a', 'Bullish', ?)",
                 ((t0 - timedelta(minutes=5)).isoformat(), json.dumps(_rep("XAUUSD", 100.0, "Bullish"))))
    conn.execute("INSERT INTO analyses (code, created_at, cycle_id, bias, report_json) VALUES ('XAUUSD', ?, 'b', 'Bearish', ?)",
                 ((now - timedelta(minutes=5)).isoformat(), json.dumps(_rep("XAUUSD", 101.5, "Bearish"))))
    from src.store.db import _plans_schema
    _plans_schema(conn)
    conn.execute("INSERT INTO kora_plans (dedupe_key, code, setup, setup_name, direction, created_at, status, resolved_at, result_r) "
                 "VALUES ('k1', 'XAUUSD', 'trend_pullback', 'Trend pullback', 'long', ?, 'won', ?, 2.0)",
                 ((t0 - timedelta(days=1)).isoformat(), (now - timedelta(hours=2)).isoformat()))
    conn.execute("INSERT INTO kora_plans (dedupe_key, code, setup, setup_name, direction, created_at, status, resolved_at, result_r) "
                 "VALUES ('k2', 'XAUUSD', 'trend_pullback', 'Trend pullback', 'short', ?, 'lost', ?, -1.0)",
                 ((t0 - timedelta(days=3)).isoformat(), (t0 - timedelta(days=2)).isoformat()))          # before the window
    conn.commit()
    kv_set(conn, "line_alerts", [{"id": "a1", "code": "XAGUSD", "status": "fired", "price": 30.1, "fired_price": 30.12,
                                  "ended_at": (now - timedelta(hours=1)).isoformat()}])
    d = SN.digest(conn, t0, now, codes=["XAUUSD"])
    texts = [i["text"] for i in d["items"]]
    assert any("hit its target (+2.00R)" in t for t in texts)
    assert not any("-1.00R" in t for t in texts)
    assert any("line alert on XAGUSD" in t for t in texts)
    assert "XAUUSD turned Bearish (was Bullish)" in texts
    assert any("XAUUSD +1.50%" in t for t in texts)
    assert d["items"][0]["kind"] in ("alert", "trades")                       # your own events come first
    quiet = SN.digest(conn, now - timedelta(minutes=30), now, codes=["XAUUSD"])
    assert not any(i["kind"] == "plan" for i in quiet["items"])
    assert SN.digest(conn, now - timedelta(days=90), now)["clipped"] is True


def test_since_api_validates_the_time(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    assert c.get("/api/since?t=yesterday").status_code == 400
    d = c.get("/api/since?t=" + (datetime.now(UTC) - timedelta(hours=3)).isoformat().replace("+00:00", "Z")).get_json()
    assert "items" in d and d["clipped"] is False


# ---------------------------------------------------------------- Market DNA
def _walk(hours, start=datetime(2026, 6, 1, tzinfo=UTC), seed=1, vol_by_hour=None):
    r = random.Random(seed)
    p, out = 100.0, []
    for i in range(hours):
        t = start + timedelta(hours=i)
        v = (vol_by_hour or {}).get(t.hour, 0.1)
        o = p
        p = o * (1 + r.gauss(0, v) / 100)
        out.append({"time": t.isoformat(), "open": o, "high": max(o, p) * (1 + v / 400), "low": min(o, p) * (1 - v / 400), "close": p})
    return out


def _daily_from(h1):
    days = {}
    for c in h1:
        days.setdefault(c["time"][:10], []).append(c)
    return [{"time": k + "T00:00:00+00:00", "open": v[0]["open"], "high": max(x["high"] for x in v),
             "low": min(x["low"] for x in v), "close": v[-1]["close"]} for k, v in sorted(days.items())]


def test_dna_finds_the_active_hours_and_no_fake_drift():
    # 13:00-16:00 UTC is five times as volatile: the heatmap must show it; a random walk must show no drift
    h1 = _walk(24 * 150, vol_by_hour={h: 0.5 for h in (13, 14, 15, 16)})
    now = datetime.fromisoformat(h1[-1]["time"]) + timedelta(hours=2)
    d = DNA.build("TEST", h1, _daily_from(h1), now=now)
    assert d["enough"] and d["hourly"]["days"] >= 140
    tue = d["hourly"]["heat"][1]                                                # New York time: 13 UTC = 09:00 EDT
    busy, calm = tue[9], tue[2]
    assert busy > 3 * calm
    assert d["hourly"]["drift"] == [] and "No hour of the week drifts" in " ".join(d["notes"])
    used = d["hourly"]["used_by_hour"]
    assert used[16] == 100 and used[17] < used[10] < used[16]                  # the day starts at 17:00 NY
    assert abs(sum(d["hourly"]["high_hour"]) - 100) < 1


def test_dna_trading_day_keeps_asia_in_one_day():
    from zoneinfo import ZoneInfo
    ny = ZoneInfo("America/New_York")
    eve = datetime(2027, 1, 4, 20, tzinfo=ny)                                    # Tokyo morning, New York evening
    assert DNA.trading_day(eve) == DNA.trading_day(datetime(2027, 1, 5, 3, tzinfo=ny))
    assert DNA.trading_day(datetime(2027, 1, 5, 16, 59, tzinfo=ny)) != DNA.trading_day(datetime(2027, 1, 5, 17, 0, tzinfo=ny))


def test_dna_says_when_there_is_too_little_history_and_rates_today():
    short = _walk(24 * 5)
    d = DNA.build("TEST", short, _daily_from(short), now=datetime.fromisoformat(short[-1]["time"]) + timedelta(hours=2))
    assert d["enough"] is False and "too little" in d["notes"][0]
    h1 = _walk(24 * 100, seed=3)
    d = DNA.build("TEST", h1, _daily_from(h1), now=datetime.fromisoformat(h1[-1]["time"]) + timedelta(minutes=30))
    t = d["daily"]["today"]
    assert 0 <= t["rank"] <= 100 and t["days"] >= 20 and d["daily"]["range_p"][10] <= d["daily"]["range_p"][90]
    for s in d["daily"]["streaks"]:
        assert s["ci"][0] <= s["same_pct"] <= s["ci"][1]


def test_dna_t_critical_values():
    assert abs(DNA._t_crit(0.05, 10) - 2.228) < 0.01 and abs(DNA._t_crit(0.05, 30) - 2.042) < 0.01


def test_dna_api_and_page(tmp_path, monkeypatch):
    import src.dashboard.app as A
    c, conn = _client(tmp_path, monkeypatch)
    h1 = _walk(24 * 60)
    monkeypatch.setattr(A, "_chart_candles", lambda conn, meta, tf, n: h1 if tf == "H1" else _daily_from(h1))
    A._DNA_CACHE.clear()
    d = c.get("/api/dna/XAUUSD").get_json()
    assert d["code"] == "XAUUSD" and d["enough"] and len(d["hourly"]["heat"]) == 7
    assert c.get("/api/dna/NOPE").status_code == 404
    page = c.get("/kora/XAUUSD").get_data(as_text=True)
    assert 'id="dna-panel"' in page and "dna.js" in page


# ---------------------------------------------------------------- icons
def test_every_icon_the_pages_use_is_in_the_small_bundle():
    bundle = (ROOT / "src/dashboard/static/vendor/icons.js").read_text(encoding="utf-8")
    have = set(json.loads(re.search(r"const I = (\{.*?\});\n", bundle, re.S).group(1)))
    used = set()
    for f in list((ROOT / "src/dashboard/templates").glob("*.html")) + list((ROOT / "src/dashboard/static").glob("*.js")):
        used |= set(re.findall(r'data-lucide="([a-z0-9-]+)"', f.read_text(encoding="utf-8")))
    from src.dashboard.app import PAGES
    used |= {p[3] for p in PAGES.values()}
    missing = sorted(used - have)
    assert not missing, f"run: node scripts/build_icons.js  (missing {missing})"
    base = (ROOT / "src/dashboard/templates/base.html").read_text(encoding="utf-8")
    assert "vendor/icons.js" in base and "lucide.min.js" not in base


# ---------------------------------------------------------------- second pass: denser pages made shorter
def test_settings_has_a_section_bar_and_folds_the_watchlist(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    html = c.get("/settings").get_data(as_text=True)
    assert 'class="set-nav"' in html
    for anchor in ("connections", "keys", "analyst", "guardrails", "setups", "watchlist", "brief", "notify"):
        assert f'href="#{anchor}"' in html and f'id="{anchor}"' in html, anchor
    assert '<details class="wl-more">' in html and "Watching:</b> XAUUSD, XAGUSD" in html
    assert '<details class="wl-more" open>' in c.get("/settings?edit=watchlist").get_data(as_text=True)


def test_playbook_folds_markets_with_nothing_to_show(tmp_path, monkeypatch):
    c, conn = _client(tmp_path, monkeypatch)
    html = c.get("/playbook").get_data(as_text=True)
    assert "Nothing to show yet" in html and 'class="pbq"' in html


def test_keyboard_sheet_and_go_keys_are_on_every_page():
    js = (ROOT / "src/dashboard/static/kora.js").read_text(encoding="utf-8")
    assert "shortcutSheet" in js and "GO = {t: ['/', 'Today']" in js
