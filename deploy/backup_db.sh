#!/usr/bin/env bash
# Safe online copy of Kora's database (works while Kora is running).
#     bash deploy/backup_db.sh            -> backups/trades-YYYYmmdd-HHMM.db
# Keeps the newest 14. Add to cron for daily backups:
#     (crontab -l 2>/dev/null; echo "17 3 * * * cd $PWD && bash deploy/backup_db.sh") | crontab -
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p backups
out="backups/trades-$(date +%Y%m%d-%H%M).db"
sqlite3 data/trades.db ".backup '$out'"
ls -1t backups/trades-*.db | tail -n +15 | xargs -r rm --
echo "Saved $out"
