"""S7.07: the concurrent-load benchmark records every measure the brief asks for, and its verdict never jumps to new
infrastructure."""
import importlib.util
import json
from pathlib import Path

_spec = importlib.util.spec_from_file_location("bench_load", Path("scripts/bench_load.py"))
BL = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(BL)


def _phase(p95_delay, p95_scan, locked=0):
    return {"scan_delay_s": {"p95": p95_delay}, "scan_duration_s": {"p95": p95_scan},
            "contention": {"scan": {"writes": 10, "p95_write_s": 0.01, "locked": locked}}}


def test_committed_benchmark_has_every_measure():
    r = json.loads(Path("docs/implementation/bench_load.json").read_text())
    ld = r["loaded"]
    for k in ("scan_delay_s", "peak_rss_mb", "contention", "storage_growth_mb", "queue_age_min", "atlas_spend_estimate_usd",
              "reviews", "research_runs", "backups"):
        assert k in ld, k
    assert ld["research_trades_simulated"] > 0          # research really ran, not an empty loop
    assert ld["backups"]["ok"] >= 1 and ld["backups"]["errors"] == 0
    assert any("Windows PC" in x for x in r["limits"])  # says plainly the numbers come from the build container


def test_verdict_prefers_cheap_remedies_and_never_names_a_migration():
    ok = BL.verdict(_phase(0.0, 0.2), _phase(0.1, 1.6), 5.0)
    bad = BL.verdict(_phase(0.0, 0.2), _phase(2.0, 1.6, locked=3), 5.0)
    assert "no infrastructure change" in ok[0]
    assert "Cheaper remedies first" in bad[0]
    text = " ".join(ok + bad).lower()
    for word in ("ubuntu", "redis", "postgres", "fastapi", "cloud host"):
        assert word not in text


def test_benchmark_loads_and_measures_on_windows_without_resource(monkeypatch):
    """The PC is Windows, where the `resource` module doesn't exist: the script must still load and run, reading peak
    memory from the OS instead (or reporting it as not measured, never crashing)."""
    import sys
    monkeypatch.setitem(sys.modules, "resource", None)        # import resource -> ImportError, as on Windows
    monkeypatch.setattr(sys, "platform", "win32")
    spec = importlib.util.spec_from_file_location("bench_load_win", Path("scripts/bench_load.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    v = mod.rss_mb()                                           # no kernel32 here: must degrade to None, not raise
    assert v is None or v > 0


def test_no_unix_only_module_is_imported_at_the_top_of_any_script_or_module():
    """Kora runs on Windows: a top-level import of a Unix-only module crashes the script before it starts."""
    import re
    unix_only = ("resource", "fcntl", "pwd", "grp", "termios", "posix", "crypt", "readline")
    pat = re.compile(r"^(?:import|from)\s+(" + "|".join(unix_only) + r")\b", re.M)
    bad = []
    for root in ("scripts", "src"):
        for f in Path(root).rglob("*.py"):
            for m in pat.finditer(f.read_text(encoding="utf-8")):
                bad.append(f"{f}: {m.group(0)}")
    assert not bad, bad
