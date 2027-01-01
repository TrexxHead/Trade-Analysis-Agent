# Concurrent-load benchmark

Run 2026-12-19T04:26:36+00:00 on Linux x86_64, Python 3.13.18, 4 CPUs. Markets: XAUUSD, XAGUSD, V75, BOOM1000, CRASH1000. The scan interval is compressed to 5 s for the test (the real one is 15 minutes).

| | Scanning alone | Everything at once |
|---|---|---|
| Scans completed | 4 | 9 |
| Scan duration, median / p95 (s) | 0.17 / 0.17 | 1.15 / 1.73 |
| Scan delay, median / p95 / max (s) | 0.00 / 0.00 / 0.00 | 0.01 / 0.01 / 0.01 |
| Peak memory (MB, whole process) | 32.2 | 50.3 |
| Database growth (MB) | 1.11 | 3.81 |

**Database contention (loaded run)**

| Worker | Writes | p95 write time (s) | 'database is locked' |
|---|---|---|---|
| scan | 45 | 0.0543 | 0 |
| review | 14 | 2.3312 | 0 |
| sync | 80 | 0.4366 | 0 |

Review and sync write times include the stand-ins' own delays (Atlas: two calls of 0.4 s; mirror: 0.05 s per row), so they are not lock waits.

- Atlas reviews: 14 (p95 2.33 s each, stand-in with a 0.4 s delay per call); estimated spend 28 calls ≈ $0.0126 at the configured price.
- Research backtests completed: 702 (one strategy × all its exits on a year of H1 each; 293630 simulated trades, 0 errors). The research thread runs flat out on purpose: it is the worst case.
- Backups: 4 ok, 0 failed (p95 3.27 s).
- Feedback queue age: max 0 min.

## Verdict

- Scans stayed on schedule under load (p95 delay 0.01 s against a 5 s cycle) with no 'database is locked' errors: no infrastructure change is justified by this measurement.
- A scan took 10.2× as long under load (p95 1.73 s vs 0.17 s alone). The cause is CPU: research and scanning share one Python process, so a research run that never pauses slows the scan. The real interval is 15 minutes, so this is far from a limit; if it ever matters, run research in its own process or outside scan minutes before buying hardware.

## Limits

- Simulated candles and a stand-in Atlas: real network latency and MT5 calls are not included.
- Run on the build container, not on your Windows PC: re-run there with py -3.13 scripts/bench_load.py for numbers that count.

No migration to another OS, Redis, PostgreSQL, FastAPI or a cloud host is recommended without a measured limit that cheaper remedies didn't fix.
