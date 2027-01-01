# Concurrent-load benchmark

Run 2026-12-22T05:04:46+00:00 on Windows AMD64, Python 3.13.14, 2 CPUs. Markets: XAUUSD, XAGUSD, V75, BOOM1000, CRASH1000. The scan interval is compressed to 5 s for the test (the real one is 15 minutes).

| | Scanning alone | Everything at once |
|---|---|---|
| Scans completed | 3 | 7 |
| Scan duration, median / p95 (s) | 0.71 / 1.34 | 2.01 / 2.46 |
| Scan delay, median / p95 / max (s) | 0.00 / 0.00 / 0.00 | 0.03 / 0.17 / 0.17 |
| Peak memory (MB, whole process) | 38.7 | 55.7 |
| Database growth (MB) | 0.26 | 0.64 |

**Database contention (loaded run)**

| Worker | Writes | p95 write time (s) | 'database is locked' |
|---|---|---|---|
| scan | 35 | 0.1031 | 0 |
| review | 6 | 2.3376 | 0 |
| sync | 68 | 0.4815 | 0 |

Review and sync write times include the stand-ins' own delays (Atlas: two calls of 0.4 s; mirror: 0.05 s per row), so they are not lock waits.

- Atlas reviews: 6 (p95 2.34 s each, stand-in with a 0.4 s delay per call); estimated spend 12 calls ≈ $0.0054 at the configured price.
- Research backtests completed: 80 (one strategy × all its exits on a year of H1 each; 33210 simulated trades, 0 errors). The research thread runs flat out on purpose: it is the worst case.
- Backups: 4 ok, 0 failed (p95 2.39 s).
- Feedback queue age: max 0 min.

## Verdict

- Scans stayed on schedule under load (p95 delay 0.17 s against a 5 s cycle) with no 'database is locked' errors: no infrastructure change is justified by this measurement.
- A scan took 1.8× as long under load (p95 2.46 s vs 1.34 s alone). The cause is CPU: research and scanning share one Python process, so a research run that never pauses slows the scan. The real interval is 15 minutes, so this is far from a limit; if it ever matters, run research in its own process or outside scan minutes before buying hardware.

## Limits

- Simulated candles and a stand-in Atlas: real network latency and MT5 calls are not included.
- Measured on your PC (copied from the run's own output on 2026-12-22; the run itself crashed while saving this file, a Windows text-encoding bug since fixed).

No migration to another OS, Redis, PostgreSQL, FastAPI or a cloud host is recommended without a measured limit that cheaper remedies didn't fix.
