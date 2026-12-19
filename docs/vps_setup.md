# Running Kora on a Windows VPS (with your PC off)

**Status: a guide only.** Nothing here has been bought, provisioned or deployed. A VPS is a paid service and needs your
decision. Kora stays analysis-only on a VPS exactly as on your PC: MT5 access is read-only, and nothing can place, change
or close a trade.

## Should you?

Decide from measurements, not from a hunch:

- **The uptime baseline:** Data health → *Uptime* gives a verdict after 14 days of incidents.
  - If Kora is down mainly because the laptop sleeps, shuts down or loses Wi-Fi, a VPS fixes that.
  - If the downtime comes from the feed or MT5 itself, a VPS doesn't help.
- **The load benchmark:** `docs/implementation/bench_load.md` shows the current stack is nowhere near its limits.
  - Re-run it on your PC first: `py -3.13 scripts/bench_load.py`.
  - A VPS is for uptime, not for speed.
- **Cheaper option first:** keep the PC on and plugged in. `KORA_KEEP_AWAKE` is already on, and `install_autostart.bat`
  restarts everything at log-in.

**What would justify keeping or cancelling a VPS:** after 30 days, compare missed scans and alert delays against the PC
baseline. Cancel if they aren't materially better.

## What to compare before buying

Prices change, and none are quoted here. For each provider you consider, check:

| Question | Why it matters |
|---|---|
| **Windows** Server licence included? | MT5 terminals are Windows programs. A Linux VPS can't run them without extra work. |
| At least 2 vCPU, 4 GB RAM, 40 GB SSD | Two MT5 terminals, Python and the dashboard. Your current total database size plus backups fits in a few GB (see Data health → Reviews → storage growth). |
| Location near Deriv's servers | Lower latency to the broker. Kora doesn't trade, so this matters little. |
| Monthly price and setup fee | For the cost register: first-year cost = setup + 12 × monthly. |
| How you cancel, and what happens to the disk | Exit cost: copy your backups off first. |
| Snapshots or backups offered | Kora's own encrypted backups still run. Provider snapshots are a second copy. |

## Setup (about 1–2 hours)

1. **Secure it first.**
   - Set a long administrator password and turn on Windows Update.
   - Install **Tailscale** and sign in with the same account as your phone and PC.
   - In the provider's firewall, block RDP (port 3389) from the internet. Connect only over Tailscale, using the
     VPS's `100.x` address.
   - Don't open any other ports. See `docs/remote_access.md`: serve, never funnel.
2. **Install the tools.**
   - Install Python 3.13 64-bit from python.org. (The Microsoft Store build also works.)
   - Install Git for Windows and both MT5 terminals: live and demo, from Deriv.
   - Log each terminal in once by hand. MT5 remembers the account.
3. **Get the code.** In Git Bash:
   ```bash
   cd ~ && git clone https://github.com/TrexxHead/Trade-Analysis-Agent.git
   ```
   ```bash
   cd ~/Trade-Analysis-Agent && git checkout claude/nifty-cerf-oqqv2t
   ```
   ```bash
   py -3.13 -m pip install -r requirements.txt
   ```
4. **Move your data, without exposing secrets.**
   - On the PC, stop Kora and make a fresh backup: `py -3.13 scripts/backup_kora.py --now`.
   - Copy the newest `backups/` folder to the VPS through Tailscale file sharing, or your own cloud drive.
   - Restore it with the steps in `docs/governance/runbook_backup_restore.md`.
   - Copy `.env` across the same private way. **Never paste it into a chat, an email or a repo.**
   - Fix `MT5_PATH` and `MT5_DEMO_PATH` for the VPS's install folders, and check there is only one `MT5_PATH` line.
   - If backups are encrypted, `KORA_BACKUP_KEY` must be the same on both machines.
5. **Check it.**
   - Run `py -3.13 scripts/doctor.py`. It must find both terminals, Telegram and Claude.
   - Run the restore drill: `py -3.13 scripts/backup_kora.py --drill`.
6. **Start it.**
   - Run `install_autostart.bat`, then set Windows to log in automatically after a reboot (`netplwiz`).
   - Add the dashboard to Tailscale: `tailscale serve --bg 5000`.
7. **Run only one Kora.** Stop the service on your PC, or two copies will send duplicate alerts. The PC can still run
   the dashboard against its own copy for reading, but only one machine should run `run_kora.py`.

## Rollback

- Stop Kora on the VPS.
- Take a backup there and copy it back to the PC.
- Restore it on the PC, then start the PC's autostart again.
- Cancel the VPS only after the PC has run cleanly for a day.

## Not included on purpose

There is no automatic provisioning or deployment script, and no move to Linux, Docker, PostgreSQL, Redis or another web
framework. The brief rules those out without a measured need.
