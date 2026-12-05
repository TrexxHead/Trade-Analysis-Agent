#!/usr/bin/env bash
# Kora cloud server - one-command setup for a fresh Ubuntu 22.04/24.04 VM
# (Oracle Cloud Always Free, or any VPS). Run from inside the cloned repo:
#
#     bash deploy/setup_cloud.sh
#
# What it does (safe to re-run - it keeps your existing .env):
#   1. installs Python, Caddy (automatic HTTPS) and a little swap if RAM is small
#   2. creates .venv and installs Kora's requirements
#   3. writes .env (dashboard password, sync token, Deriv feed, cloud mode)
#   4. installs two systemd services that start on boot and restart on failure:
#        kora-service    - the analysis agent on the free Deriv feed
#        kora-dashboard  - the hub on 127.0.0.1:5000 (only Caddy can reach it)
#   5. points Caddy at your domain and opens ports 80/443 in the VM firewall
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
USER_NAME="$(id -un)"
cd "$REPO"
say() { printf '\n\033[1;32m==> %s\033[0m\n' "$*"; }
need_sudo() { if [ "$(id -u)" -ne 0 ]; then sudo "$@"; else "$@"; fi; }

# ---------------------------------------------------------------- inputs
PUBLIC_IP="$(curl -fsS -4 https://ifconfig.me 2>/dev/null || curl -fsS -4 https://api.ipify.org 2>/dev/null || echo '')"
DOMAIN="${KORA_DOMAIN:-}"
if [ -z "$DOMAIN" ]; then
  echo
  echo "Which web address should Kora use? e.g. kora.yourdomain.com or yourname.duckdns.org"
  echo "Its DNS must already point at this server's public IP (${PUBLIC_IP:-unknown})."
  echo "Press Enter with nothing typed to use a free automatic address instead."
  read -r -p "Address: " DOMAIN
fi
if [ -z "$DOMAIN" ]; then
  [ -n "$PUBLIC_IP" ] || { echo "Couldn't detect the public IP - rerun with KORA_DOMAIN=your.address"; exit 1; }
  DOMAIN="${PUBLIC_IP//./-}.sslip.io"
  echo "Using $DOMAIN (free, resolves to $PUBLIC_IP)."
fi

# ---------------------------------------------------------------- packages
say "Installing system packages"
need_sudo apt-get update -y
need_sudo apt-get install -y python3 python3-venv python3-pip git curl sqlite3 debian-keyring debian-archive-keyring apt-transport-https gnupg
if ! command -v caddy >/dev/null 2>&1; then
  if ! need_sudo apt-get install -y caddy; then
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | need_sudo gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | need_sudo tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
    need_sudo apt-get update -y && need_sudo apt-get install -y caddy
  fi
fi

# small VMs (1 GB) need swap for pip installs and research runs
MEM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
if [ "$MEM_MB" -lt 2000 ] && ! swapon --show | grep -q /swapfile; then
  say "Adding 2 GB swap (this VM has ${MEM_MB} MB RAM)"
  need_sudo fallocate -l 2G /swapfile && need_sudo chmod 600 /swapfile
  need_sudo mkswap /swapfile && need_sudo swapon /swapfile
  grep -q /swapfile /etc/fstab || echo '/swapfile none swap sw 0 0' | need_sudo tee -a /etc/fstab >/dev/null
fi

# ---------------------------------------------------------------- python
say "Creating the Python environment"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install --upgrade pip -q
.venv/bin/pip install -r requirements.txt -q
.venv/bin/pip install anthropic -q || echo "(anthropic SDK install failed - Kora still works offline; retry later)"
mkdir -p data

# ---------------------------------------------------------------- .env
say "Writing .env"
touch .env && chmod 600 .env
setenv() {   # setenv KEY VALUE  (only if KEY is missing or empty)
  if ! grep -qE "^$1=.+" .env; then
    grep -vE "^$1=" .env > .env.tmp || true; mv .env.tmp .env
    printf '%s=%s\n' "$1" "$2" >> .env
  fi
}
force_env() { grep -vE "^$1=" .env > .env.tmp || true; mv .env.tmp .env; printf '%s=%s\n' "$1" "$2" >> .env; chmod 600 .env; }
rand() { python3 -c "import secrets; print(secrets.token_urlsafe($1))"; }

if ! grep -qE '^DASHBOARD_PASSWORD=.+' .env; then
  echo
  echo "Choose the password you'll type to open Kora on your phone/laptop (min 10 characters)."
  while true; do
    read -r -s -p "Dashboard password: " PW; echo
    [ "${#PW}" -ge 10 ] && break
    echo "Too short - use at least 10 characters."
  done
  force_env DASHBOARD_PASSWORD "$PW"
fi
setenv KORA_SYNC_TOKEN "$(rand 32)"
setenv FLASK_SECRET "$(rand 32)"
force_env KORA_DATA_SOURCE deriv
force_env KORA_PUBLIC 1
force_env DASHBOARD_PUBLIC_URL "https://$DOMAIN"
if ! grep -qE '^ANTHROPIC_API_KEY=.+' .env; then
  echo
  echo "Optional: paste your Anthropic API key so Kora can use Claude (input is hidden; Enter to skip)."
  read -r -s -p "ANTHROPIC_API_KEY: " AK; echo
  [ -n "$AK" ] && force_env ANTHROPIC_API_KEY "$AK"
fi
chmod 600 .env

# ---------------------------------------------------------------- systemd
say "Installing services"
unit() {   # unit NAME DESCRIPTION COMMAND
  need_sudo tee "/etc/systemd/system/$1.service" >/dev/null <<UNIT
[Unit]
Description=$2
After=network-online.target
Wants=network-online.target

[Service]
User=$USER_NAME
WorkingDirectory=$REPO
EnvironmentFile=$REPO/.env
Environment=PYTHONUNBUFFERED=1
ExecStart=$3
Restart=always
RestartSec=10
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
UNIT
}
unit kora-service "Kora analysis agent (Deriv feed)" "$REPO/.venv/bin/python scripts/run_kora.py"
unit kora-dashboard "Kora Terminal hub" "$REPO/.venv/bin/python scripts/run_dashboard.py --host 127.0.0.1 --port 5000"
need_sudo systemctl daemon-reload
need_sudo systemctl enable --now kora-service kora-dashboard
need_sudo systemctl restart kora-service kora-dashboard

# ---------------------------------------------------------------- caddy (HTTPS)
say "Configuring HTTPS for $DOMAIN"
need_sudo tee /etc/caddy/Caddyfile >/dev/null <<CADDY
$DOMAIN {
	encode zstd gzip
	reverse_proxy 127.0.0.1:5000
	header {
		Strict-Transport-Security "max-age=31536000"
		X-Content-Type-Options nosniff
		X-Frame-Options DENY
		Referrer-Policy same-origin
		-Server
	}
}
CADDY
need_sudo systemctl enable caddy >/dev/null 2>&1 || true
need_sudo systemctl reload caddy 2>/dev/null || need_sudo systemctl restart caddy

# ---------------------------------------------------------------- firewall
# Oracle's Ubuntu images ship iptables rules that block everything but SSH.
say "Opening ports 80 and 443 in the VM firewall"
if command -v iptables >/dev/null 2>&1; then
  for p in 80 443; do
    need_sudo iptables -C INPUT -p tcp --dport $p -j ACCEPT 2>/dev/null || need_sudo iptables -I INPUT 5 -p tcp --dport $p -j ACCEPT 2>/dev/null || need_sudo iptables -I INPUT -p tcp --dport $p -j ACCEPT
  done
  if command -v netfilter-persistent >/dev/null 2>&1; then need_sudo netfilter-persistent save >/dev/null 2>&1 || true
  else need_sudo DEBIAN_FRONTEND=noninteractive apt-get install -y iptables-persistent >/dev/null 2>&1 && need_sudo netfilter-persistent save >/dev/null 2>&1 || true; fi
fi
if command -v ufw >/dev/null 2>&1 && need_sudo ufw status | grep -q active; then need_sudo ufw allow 80,443/tcp; fi

# ---------------------------------------------------------------- done
sleep 3
OK_DASH=$(curl -fsS -o /dev/null -w '%{http_code}' http://127.0.0.1:5000/login || echo down)
TOKEN=$(grep -E '^KORA_SYNC_TOKEN=' .env | cut -d= -f2-)
cat <<DONE

==========================================================================
 Kora is installed.   Hub (local check): $OK_DASH

 Open on any device:  https://$DOMAIN
   (the HTTPS certificate is issued on the first visit - allow ~30 seconds;
    if it doesn't load, check the Oracle "Ingress rules" step in the guide)

 For the PC sync agent, add these two lines to .env on your Windows PC:

   KORA_CLOUD_URL=https://$DOMAIN
   KORA_SYNC_TOKEN=$TOKEN

 Useful commands:
   systemctl status kora-service kora-dashboard     # are they running?
   journalctl -u kora-service -f                    # live log
   bash deploy/update.sh                            # pull updates + restart
==========================================================================
DONE
