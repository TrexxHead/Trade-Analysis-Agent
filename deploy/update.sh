#!/usr/bin/env bash
# Pull the latest Kora code onto the cloud server and restart it.
#     bash deploy/update.sh
set -euo pipefail
cd "$(dirname "$0")/.."
git pull --ff-only
.venv/bin/pip install -r requirements.txt -q
sudo systemctl restart kora-service kora-dashboard
sleep 2
systemctl --no-pager --lines=0 status kora-service kora-dashboard | grep -E '●|Active'
echo "Updated to $(git log --oneline -1)"
