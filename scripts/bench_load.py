"""Concurrent-load benchmark (S7.07): does Kora's current stack (Python + SQLite WAL on one PC) cope when scanning,
Atlas reviews, research, backups and feedback sync all run at once?

Runs entirely on simulated candles in a temporary folder: no network, no MT5, no real data, no spend (Atlas is a
stand-in with an artificial delay; its token cost is estimated from the configured price).

Measures, for a baseline run (scanning alone) and a loaded run (everything at once):
  * scan duration and scan delay (how late each scheduled scan started), median and p95
  * peak memory (resident set size of this process)
  * database contention: write waits and "database is locked" errors per worker
  * storage growth of the database files
  * feedback queue age (oldest item waiting) and Atlas spend estimate

    py -3.13 scripts/bench_load.py                 # about a minute; writes data/bench/bench_load.{md,json} (not in git)
    python3 scripts/bench_load.py --evidence       # build container: writes docs/implementation/bench_load.{md,json}
    python3 scripts/bench_load.py --seconds 20 --no-write
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

MARKETS = ["XAUUSD", "XAGUSD", "V75", "BOOM1000", "CRASH1000"]
TFS = {"D1": 220, "H4": 300, "H1": 400, "M15": 400}


def pct(xs, q):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def rss_mb() -> float | None:
    """Peak resident memory of this process in MB, or None where it can't be read. `resource` exists only on
    Linux/macOS, so Windows asks the OS directly (GetProcessMemoryInfo, standard library ctypes, nothing to install)."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class PMC(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

            pmc = PMC()
            pmc.cb = ctypes.sizeof(PMC)
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            try:
                fn = k32.K32GetProcessMemoryInfo
            except AttributeError:
                fn = ctypes.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
            fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
            fn.restype = wintypes.BOOL
            if fn(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return round(pmc.PeakWorkingSetSize / (1024 * 1024), 1)
        except Exception:
            pass
        return None
    try:
        import resource
    except ImportError:
        return None
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(r / 1024 if sys.platform != "darwin" else r / 1e6, 1)


class Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.d: dict = {}

    def add(self, k, v):
        with self.lock:
            self.d.setdefault(k, []).append(v)

    def inc(self, k, n=1):
        with self.lock:
            self.d[k] = self.d.get(k, 0) + n


def timed_write(st: Stats, worker: str, fn):
    """Run a DB write; count lock errors and measure how long it took (contention shows up as waiting)."""
    t0 = time.perf_counter()
    try:
        return fn()
    except sqlite3.OperationalError as e:
        if "locked" in str(e) or "busy" in str(e):
            st.inc(f"{worker}.locked")
            return None
        raise
    finally:
        st.add(f"{worker}.write_s", time.perf_counter() - t0)


def scanner(stop: threading.Event, st: Stats, every_s: float, candles: dict):
    from src.analyst.config import by_code
    from src.analyst.engine import analyse_instrument
    from src.governance import gate as GATE
    from src.store.db import get_connection, save_analysis
    conn = get_connection(os.environ["KORA_DB_PATH"])
    cat = by_code()
    nxt = time.perf_counter()
    cycle = 0
    while not stop.is_set():
        start = time.perf_counter()
        st.add("scan.delay_s", max(0.0, start - nxt))
        try:
            env = GATE.Env.load(conn, None, "sim", last_cycle_at=None)
        except Exception:
            env = None
        for code in MARKETS:
            meta = cat[code]
            rep = analyse_instrument(meta, candles[code], "H1", {}, {}, live_price=None)
            if env is not None:
                try:
                    GATE.evaluate_report(env, rep, meta, candles[code])
                except Exception:
                    st.inc("scan.gate_errors")
            timed_write(st, "scan", lambda: save_analysis(conn, code, f"bench-{cycle}", rep))
        st.add("scan.duration_s", time.perf_counter() - start)
        cycle += 1
        nxt += every_s
        wait = nxt - time.perf_counter()
        if wait > 0:
            stop.wait(wait)
    conn.close()                            # Windows can't delete the temp folder while a connection is open


def reviewer(stop: threading.Event, st: Stats, candles: dict, delay_s: float):
    from src.agents import orchestrator as OR
    from src.agents.providers import FakeProvider
    from src.store.db import get_connection
    from tests.test_agents import GOOD, Env, _rep
    conn = get_connection(os.environ["KORA_DB_PATH"])

    def reply(instr, user):
        time.sleep(delay_s)                 # stands in for the network round trip
        return dict(GOOD)
    fp = FakeProvider(reply)
    i = 0
    while not stop.is_set():
        rep, cand = _rep(sid=f"bench-sig-{i}")
        t0 = time.perf_counter()
        try:
            timed_write(st, "review", lambda: OR.review_candidate(conn, {"atlas": dict(OR.DEFAULTS)}, Env(), rep, {}, cand,
                                                               {"H1": candles["XAUUSD"]["H1"][-60:]}, provider=fp))
            st.inc("review.calls", 2)
        except Exception:
            st.inc("review.errors")
        st.add("review.duration_s", time.perf_counter() - t0)
        i += 1
        stop.wait(0.5)
    conn.close()


def researcher(stop: threading.Event, st: Stats, candles: dict):
    from src.analyst import library as L
    from src.analyst import rules as R
    from src.analyst.config import by_code
    from src.live.sim import gen_candles
    meta = by_code()["XAUUSD"]
    year = gen_candles("XAUUSD", "H1", 3000)          # about a year of H1, like a real research run
    presets = [p for p in L.PRESETS if not R.is_smc(p.get("params") or {})][:8]
    i = 0
    while not stop.is_set():
        p = presets[i % len(presets)]
        t0 = time.perf_counter()
        try:
            r = R.run(year, p["params"], meta, cost=0.2)
            st.inc("research.trades", sum(x["all"]["n"] for x in r))
        except Exception:
            st.inc("research.errors")
        st.add("research.duration_s", time.perf_counter() - t0)
        i += 1


def backupper(stop: threading.Event, st: Stats, out: Path, every_s: float):
    from src.ops import backup
    dbs = {"trades": Path(os.environ["KORA_DB_PATH"]), "candles": Path(os.environ["KORA_CANDLES_DB"])}
    while not stop.is_set():
        t0 = time.perf_counter()
        try:
            backup.snapshot(dbs, out_root=out, label="bench")
            st.inc("backup.ok")
        except Exception as e:
            st.inc("backup.errors")
            st.add("backup.last_error", str(e)[:120])
        st.add("backup.duration_s", time.perf_counter() - t0)
        stop.wait(every_s)


class _Mirror:
    def __init__(self, delay_s):
        self.delay_s, self.rows = delay_s, {}

    def upsert(self, row, ver):
        time.sleep(self.delay_s)
        self.rows[row["capture_id"]] = row
        return row["capture_id"]


def syncer(stop: threading.Event, st: Stats):
    from src.feedback import outbox as OB
    from src.feedback import store as FS
    from src.store.db import get_connection, kv_set
    conn = get_connection(os.environ["KORA_DB_PATH"])
    kv_set(conn, "settings", {"feedback_sync": {"enabled": True, "destinations": ["notion"]}})
    m = _Mirror(0.05)
    i = 0
    while not stop.is_set():
        timed_write(st, "sync", lambda: FS.capture(conn, "idea", f"bench note {i}"))
        timed_write(st, "sync", lambda: OB.run_once(conn, {"notion": m}, limit=5))
        h = OB.health(conn)
        age = (h["destinations"].get("notion") or {}).get("oldest_min")
        if age is not None:
            st.add("sync.queue_age_min", age)
        i += 1
        stop.wait(0.3)
    conn.close()


def db_bytes() -> int:
    tot = 0
    for env in ("KORA_DB_PATH", "KORA_CANDLES_DB"):
        p = Path(os.environ[env])
        for f in p.parent.glob(p.name + "*"):
            tot += f.stat().st_size
    return tot


def _guarded(fn, st: Stats, name: str):
    """A worker that crashes would otherwise vanish silently and the report would show it as idle."""
    def run(*args):
        try:
            fn(*args)
        except Exception as e:
            st.add("worker.crashed", f"{name}: {type(e).__name__}: {str(e)[:160]}")
    return run


def run_phase(name: str, seconds: float, loaded: bool, candles: dict, scan_every: float, out: Path) -> dict:
    st = Stats()
    stop = threading.Event()
    size0 = db_bytes()

    def T(fn, args, nm):
        return threading.Thread(target=_guarded(fn, st, nm), args=args, name=nm)
    workers = [T(scanner, (stop, st, scan_every, candles), "scan")]
    if loaded:
        workers += [T(reviewer, (stop, st, candles, 0.4), "review"),
                    T(researcher, (stop, st, candles), "research"),
                    T(backupper, (stop, st, out / "backups", max(5.0, seconds / 4)), "backup"),
                    T(syncer, (stop, st), "sync")]
    for w in workers:
        w.start()
    time.sleep(seconds)
    stop.set()
    for w in workers:
        w.join(timeout=120)
    d = st.d
    res = {"phase": name, "seconds": seconds, "scans": len(d.get("scan.duration_s", [])),
           "scan_duration_s": {"median": pct(d.get("scan.duration_s"), 0.5), "p95": pct(d.get("scan.duration_s"), 0.95)},
           "scan_delay_s": {"median": pct(d.get("scan.delay_s"), 0.5), "p95": pct(d.get("scan.delay_s"), 0.95),
                            "max": max(d.get("scan.delay_s") or [0])},
           "storage_growth_mb": round((db_bytes() - size0) / 1e6, 2), "peak_rss_mb": rss_mb(),
           "worker_crashes": d.get("worker.crashed", [])}
    cont = {}
    for w in ("scan", "review", "sync"):
        ws = d.get(f"{w}.write_s") or []
        if ws:
            cont[w] = {"writes": len(ws), "p95_write_s": round(pct(ws, 0.95), 4), "locked": d.get(f"{w}.locked", 0)}
    res["contention"] = cont
    if loaded:
        res["reviews"] = len(d.get("review.duration_s", []))
        res["review_p95_s"] = pct(d.get("review.duration_s"), 0.95)
        res["research_runs"] = len(d.get("research.duration_s", []))
        res["research_trades_simulated"] = d.get("research.trades", 0)
        res["research_errors"] = d.get("research.errors", 0)
        res["backups"] = {"ok": d.get("backup.ok", 0), "errors": d.get("backup.errors", 0),
                          "p95_s": pct(d.get("backup.duration_s"), 0.95), "last_error": (d.get("backup.last_error") or [None])[-1]}
        q = d.get("sync.queue_age_min") or []
        res["queue_age_min"] = {"max": max(q) if q else 0, "p95": pct(q, 0.95)}
        calls = d.get("review.calls", 0)
        # spend estimate at the configured Atlas price (Dec 2026 pricing page, per CLAUDE.md): $0.10 in / $0.50 out per 1M
        # tokens; assume about 2,500 input and 400 output tokens per call
        res["atlas_spend_estimate_usd"] = round(calls * (2500 * 0.10 + 400 * 0.50) / 1e6, 5)
        res["atlas_calls"] = calls
    return res


def verdict(base: dict, load: dict, scan_every: float) -> list[str]:
    out = []
    p95 = load["scan_delay_s"]["p95"] or 0
    locked = sum(c["locked"] for c in load["contention"].values())
    if p95 <= 0.1 * scan_every and locked == 0:
        out.append(f"Scans stayed on schedule under load (p95 delay {p95:.2f} s against a {scan_every:.0f} s cycle) with no "
                   "'database is locked' errors: no infrastructure change is justified by this measurement.")
    else:
        out.append(f"Scans slipped under load (p95 delay {p95:.2f} s) or writes were refused ({locked} lock errors). Cheaper "
                   "remedies first: cap research concurrency, schedule research and backups off the scan minute, then re-measure.")
    ratio = (load["scan_duration_s"]["p95"] or 0) / max(1e-9, base["scan_duration_s"]["p95"] or 1e-9)
    out.append(f"A scan took {ratio:.1f}× as long under load (p95 {load['scan_duration_s']['p95']:.2f} s vs "
               f"{base['scan_duration_s']['p95']:.2f} s alone). The cause is CPU: research and scanning share one Python "
               "process, so a research run that never pauses slows the scan. The real interval is 15 minutes, so this is far "
               "from a limit; if it ever matters, run research in its own process or outside scan minutes before buying hardware.")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--scan-every", type=float, default=5.0, help="compressed scan interval for the test (the real one is 15 min)")
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--evidence", action="store_true",
                    help="write the committed copy in docs/implementation (default: data/bench, which git ignores, "
                         "so a run on the PC never leaves a changed file that blocks update_kora.bat's git pull)")
    a = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="kora-bench-"))
    os.environ["KORA_DB_PATH"] = str(tmp / "trades.db")
    os.environ["KORA_CANDLES_DB"] = str(tmp / "candles.db")
    os.environ.setdefault("KORA_DATA_SOURCE", "sim")
    os.environ.pop("KORA_BACKUP_KEY", None)
    try:
        from src.governance import ledger as GL
        from src.live.sim import gen_candles
        from src.store.db import get_connection
        c0 = get_connection(os.environ["KORA_DB_PATH"])
        GL.ensure(c0)
        c0.close()
        sqlite3.connect(os.environ["KORA_CANDLES_DB"]).close()
        candles = {c: {tf: gen_candles(c, tf, n) for tf, n in TFS.items()} for c in MARKETS}
        base = run_phase("scanning alone", a.seconds / 2, False, candles, a.scan_every, tmp)
        load = run_phase("everything at once", a.seconds, True, candles, a.scan_every, tmp)
        rep = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "machine": f"{platform.system()} {platform.machine()}, Python {platform.python_version()}, {os.cpu_count()} CPUs",
               "markets": MARKETS, "scan_every_s": a.scan_every, "baseline": base, "loaded": load,
               "verdict": verdict(base, load, a.scan_every),
               "limits": ["Simulated candles and a stand-in Atlas: real network latency and MT5 calls are not included.",
                          *([] if sys.platform == "win32" else
                            ["Run on the build container, not on your Windows PC: re-run there with "
                             "py -3.13 scripts/bench_load.py for numbers that count."])]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(json.dumps(rep, indent=2))
    if not a.no_write:
        d = ROOT / "docs" / "implementation" if a.evidence else ROOT / "data" / "bench"
        d.mkdir(parents=True, exist_ok=True)
        (d / "bench_load.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")
        (d / "bench_load.md").write_text(render(rep), encoding="utf-8")
        print(f"Saved {d / 'bench_load.md'}", file=sys.stderr)


def render(r: dict) -> str:
    b, l = r["baseline"], r["loaded"]

    def f(x, n=2):
        return "—" if x is None else f"{x:.{n}f}"
    rows = [("Scans completed", b["scans"], l["scans"]),
            ("Scan duration, median / p95 (s)", f"{f(b['scan_duration_s']['median'])} / {f(b['scan_duration_s']['p95'])}",
             f"{f(l['scan_duration_s']['median'])} / {f(l['scan_duration_s']['p95'])}"),
            ("Scan delay, median / p95 / max (s)", f"{f(b['scan_delay_s']['median'])} / {f(b['scan_delay_s']['p95'])} / {f(b['scan_delay_s']['max'])}",
             f"{f(l['scan_delay_s']['median'])} / {f(l['scan_delay_s']['p95'])} / {f(l['scan_delay_s']['max'])}"),
            ("Peak memory (MB, whole process)", b["peak_rss_mb"], l["peak_rss_mb"]),
            ("Database growth (MB)", b["storage_growth_mb"], l["storage_growth_mb"])]
    md = ["# Concurrent-load benchmark", "",
          f"Run {r['at']} on {r['machine']}. Markets: {', '.join(r['markets'])}. The scan interval is compressed to "
          f"{r['scan_every_s']:.0f} s for the test (the real one is 15 minutes).", "",
          "| | Scanning alone | Everything at once |", "|---|---|---|"]
    md += [f"| {a} | {x} | {y} |" for a, x, y in rows]
    md += ["", "**Database contention (loaded run)**", "", "| Worker | Writes | p95 write time (s) | 'database is locked' |",
           "|---|---|---|---|"]
    md += [f"| {w} | {c['writes']} | {c['p95_write_s']} | {c['locked']} |" for w, c in l["contention"].items()]
    md += ["", "Review and sync write times include the stand-ins' own delays (Atlas: two calls of 0.4 s; mirror: 0.05 s per row), "
           "so they are not lock waits.", "",
           f"- Atlas reviews: {l.get('reviews')} (p95 {f(l.get('review_p95_s'))} s each, stand-in with a 0.4 s delay per call); "
               f"estimated spend {l.get('atlas_calls')} calls ≈ ${l.get('atlas_spend_estimate_usd')} at the configured price.",
           f"- Research backtests completed: {l.get('research_runs')} (one strategy × all its exits on a year of H1 each; "
           f"{l.get('research_trades_simulated')} simulated trades, {l.get('research_errors')} errors). The research thread "
           "runs flat out on purpose: it is the worst case.",
           f"- Backups: {l['backups']['ok']} ok, {l['backups']['errors']} failed (p95 {f(l['backups']['p95_s'])} s)"
           + (f"; last error: {l['backups']['last_error']}" if l['backups']['last_error'] else "") + ".",
           f"- Feedback queue age: max {l['queue_age_min']['max']} min.", "", "## Verdict", ""]
    md += [f"- {v}" for v in r["verdict"]]
    md += ["", "## Limits", ""] + [f"- {x}" for x in r["limits"]]
    md += ["", "No migration to another OS, Redis, PostgreSQL, FastAPI or a cloud host is recommended without a measured "
               "limit that cheaper remedies didn't fix.", ""]
    return "\n".join(md)


if __name__ == "__main__":
    main()
