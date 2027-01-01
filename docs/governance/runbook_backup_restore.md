# Runbook: backups, restore drills and health

All commands run in Git Bash on the PC, from `~/Trade-Analysis-Agent`.

## What happens automatically

When the Kora service (`scripts/run_kora.py`) is running:

| What | When | Setting |
|---|---|---|
| `trades.db` snapshot | hourly | `backup.every_hours` (1) |
| `candles.db` snapshot | daily | `backup.candles_every_hours` (24) |
| Restore test of the newest snapshot | daily | always |
| Prune | after each snapshot | keeps 24 hourly / 7 daily / 4 weekly / 6 monthly |

Snapshots go to `backups/` in the repo folder. It is gitignored and never committed. Each snapshot has a
`manifest.json` with the sha256, integrity check, row counts and newest timestamps.

- **Compressed:** every snapshot is gzip-compressed, which matters because `trades.db` is over 200 MB. Older
  uncompressed snapshots still verify and restore.
- **Disk check:** a snapshot is refused if it would leave less than 2 GB free.
- **Failures are visible:** a failing backup (bad key, full disk) shows on Approvals → Service health, in Telegram
  `/status` and once in Kora's decision feed. Kora retries every 10 minutes.

## Recovery targets (RPO / RTO)

These are proposed targets. Confirm or change them; they're also listed under "Policy decisions waiting for you" in
`CHECKLIST.md`.

| Target | Proposed | What it means |
|---|---|---|
| **RPO, local** | 1 hour | At most an hour of Kora's records lost if `trades.db` breaks (hourly snapshots). |
| **RPO, offsite** | 24 hours | At most a day lost if the PC itself is lost. This only holds once you set `KORA_BACKUP_OFFSITE_DIR` with an encryption key. |
| **RTO** | 2 hours | Back up and running, following "Real recovery" below. |

The broker keeps your real trade history, so a restore never loses trades themselves: MT5 re-syncs them. What a
lost database would cost is Kora's own records: decisions, plans, journal notes, approvals and feedback.

**Timed restore drill:** restores the newest snapshot into a throwaway folder, checks every hash, the integrity and
the row counts, times it, and compares the snapshot's age with the RPO. The result shows in health
(`/healthz` → `backup.drill`). Run it monthly, or after changing anything about backups:
```bash
py -3.13 scripts/backup_kora.py --drill
```

## Commands

Snapshot now:
```bash
py -3.13 scripts/backup_kora.py --now
```
List snapshots and whether each was verified:
```bash
py -3.13 scripts/backup_kora.py --list
```
Restore-test the newest snapshot (in a scratch folder; touches nothing live):
```bash
py -3.13 scripts/backup_kora.py --verify latest
```
Restore into a **new, empty** folder:
```bash
py -3.13 scripts/backup_kora.py --restore latest --to ~/kora_restore_test
```

## Encryption and an offsite copy (optional)

1. Install the optional package:
   ```bash
   py -3.13 -m pip install --user cryptography
   ```
2. Make a key:
   ```bash
   py -3.13 scripts/backup_kora.py --new-key
   ```
3. It prints a whole line, `KORA_BACKUP_KEY=...`. In `.env`, replace the existing `KORA_BACKUP_KEY` line with that
   whole line, with nothing else on it. Save the key in your password manager too: if you lose it, the encrypted
   backups can't be restored.
4. Check it (this never prints the key), then restart Kora:
   ```bash
   py -3.13 scripts/backup_kora.py --check-key
   ```
5. To copy the encrypted snapshots offsite, set `KORA_BACKUP_OFFSITE_DIR` in `.env` to a synced folder, for example
   your OneDrive folder. Kora copies offsite **only** when encryption is on.

## Real recovery (trades.db is lost or corrupt)

1. Stop Kora and the dashboard: close their windows.
2. Restore the newest good snapshot into a new folder:
   ```bash
   py -3.13 scripts/backup_kora.py --restore latest --to ~/kora_restore
   ```
3. Check that the output says `"ok": true` for each file.
4. Move the damaged files aside rather than deleting them. Rename `data/trades.db` to `data/trades.db.broken`, and
   do the same for any `-wal` and `-shm` files.
5. Copy `~/kora_restore/trades.db` to `data/trades.db`.
6. Start Kora again (`install_autostart.bat` or the usual two commands).

Kora never restores over live data by itself. That last swap is deliberately done by hand.

## Health

The service records its health after every scan:

- **ok:** fresh scan, fresh quotes and a backup in the last 26h.
- **degraded:** decisions fail closed until it clears.
- **down:** no scan in 6 intervals.

You can see it in three places:

- **Hub:** Strategy Lab → Approvals ("Service health").
- **Telegram:** `/status`.
- **Machine-readable:** `http://127.0.0.1:5000/healthz` returns 200 when ok and 503 otherwise. It includes no account
  data. It sits behind the dashboard password when one is set.

### Heartbeat (optional, free)

Create a free check at healthchecks.io (or a similar service) with a 30-minute period and copy its ping URL. Then put
`KORA_HEARTBEAT_URL=<that url>` in `.env`. Kora pings it after each scan, with `/fail` appended when degraded. If the
PC sleeps, crashes or goes offline, the pings stop and the service emails you from outside. Only the ping is sent:
no data.
