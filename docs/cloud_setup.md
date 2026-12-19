# Kora in the cloud: open it on any device, even with your PC off

```
 ┌──────────────── Oracle Cloud (free, on 24/7) ────────────────┐
 │  kora-service   analyses XAUUSD/XAGUSD/V75/BOOM/CRASH on the  │
 │                 free Deriv feed, sends alerts and briefs       │
 │  kora-dashboard the hub, behind Caddy (HTTPS + your password)  │
 └───────────────▲───────────────────────────────▲───────────────┘
                 │ account, positions, trades     │ https://your-address
                 │ every 15 s while the PC is on  │
   ┌─────────────┴────────────┐          ┌────────┴──────────────┐
   │ Windows PC: MT5 + sync   │          │ phone / laptop / tablet│
   │ agent (sync_agent.py)    │          │ "Add to Home Screen"   │
   └──────────────────────────┘          └────────────────────────┘
```

**What changes when your PC is off:** analysis, setups, alerts, briefs,
charts, research and the journal all keep running. Your **balance and open
positions show the last values the PC sent**, marked in the sidebar as
"synced 2h ago" (amber once it's more than 2 minutes old). They update again
as soon as the PC and MT5 are back on.

**Cost:** £0. Oracle Always Free VM, free Deriv feed, free HTTPS certificate,
and a free address (DuckDNS, or the automatic `sslip.io` one). Claude usage is
billed by Anthropic as before (Haiku keeps that small).

Allow about 45 minutes the first time. Steps 1–5 happen once; after that you
only use the hub.

---

## 1. Create the free server (Oracle Cloud)

1. Sign up at **https://signup.cloud.oracle.com**. A card is needed for
   identity checks; Always Free resources are never charged. Pick a **home
   region** near you (e.g. UK South (London)). It can't be changed later.
2. In the console: **☰ → Compute → Instances → Create instance**.
   - **Name:** `kora`
   - **Image:** click *Edit* → *Change image* → **Canonical Ubuntu 24.04**
   - **Shape:** *Change shape* → **Ampere** → `VM.Standard.A1.Flex`, **2 OCPU,
     12 GB memory** (inside the free allowance). If Oracle says "out of
     capacity", try again later or choose `VM.Standard.E2.1.Micro` (AMD, also
     free; the setup adds swap for it).
   - **Networking:** leave the defaults. Make sure **Assign a public IPv4
     address** is on.
   - **Add SSH keys:** choose **Generate a key pair for me** and click **Save
     private key**. Keep the downloaded `.key` file safe, e.g. in
     `C:\Users\<you>\.ssh\kora.key`.
   - Click **Create**. When it says *Running*, copy the **Public IP address**.
3. **Open the web ports** in Oracle's network firewall:
   instance page → **Subnet** link → **Security Lists** → *Default Security
   List* → **Add Ingress Rules**:
   - Source CIDR `0.0.0.0/0`, IP protocol TCP, Destination port range `80,443`
   - Click **Add Ingress Rules**.

## 2. Get an address (pick one)

- **Your own domain:** add a DNS **A record** `kora` → your server's public
  IP. Your address is then `kora.yourdomain.com`.
- **Free DuckDNS name:** sign in at **https://www.duckdns.org**, create a
  subdomain (e.g. `mykora`) and set its IP to the server's public IP. Your
  address is then `mykora.duckdns.org`.
- **Nothing at all:** leave the address blank in step 4. The script uses
  `<your-ip>.sslip.io`, which works straight away but is harder to remember.

## 3. Connect to the server

On Windows, open **PowerShell** and run:

```
icacls $env:USERPROFILE\.ssh\kora.key /inheritance:r /grant:r "$($env:USERNAME):R"
ssh -i $env:USERPROFILE\.ssh\kora.key ubuntu@YOUR_SERVER_IP
```

Type `yes` the first time. You're in when the prompt says `ubuntu@kora`.

## 4. Install Kora (one command)

On the server:

```
git clone https://github.com/TrexxHead/Trade-Analysis-Agent.git kora && cd kora && bash deploy/setup_cloud.sh
```

> If the latest changes haven't been merged into `main` yet, add
> `-b claude/nifty-cerf-oqqv2t` after `git clone` so you get them.

The script asks for three things:

1. **Address:** the one from step 2, or Enter for the automatic one.
2. **Dashboard password:** what you'll type on your phone. Use something
   long; this guards your account data on the public internet. Repeated
   wrong guesses get locked out.
3. **Anthropic API key** (optional, hidden as you type): so Kora can use
   Claude in the cloud. You can add it later with `nano ~/kora/.env`, then
   run `sudo systemctl restart kora-dashboard kora-service`.

At the end it prints two lines, `KORA_CLOUD_URL=…` and `KORA_SYNC_TOKEN=…`.
**Copy them; you need them in step 6.** (You can view them again later with
`grep -E 'KORA_SYNC_TOKEN|DASHBOARD_PUBLIC_URL' ~/kora/.env`.)

Open `https://your-address` in a browser and sign in. The certificate is
issued on the first visit and takes up to about 30 seconds.

## 5. Move your history to the server (optional)

The sync agent in step 6 sends your MT5 trade history anyway. Copy your old
`data\trades.db` only if you want to keep everything else Kora has built up:
journal notes, saved reviews, lessons, strategies and research.

**Can't find your Kora folder on the PC?** Search File Explorer for
`trades.db`. If it isn't anywhere, skip this step; nothing is lost that the
sync agent can't resend.

1. On the PC, close the local Kora windows (`run_kora` and the dashboard).
2. On the server, stop Kora:
   ```
   sudo systemctl stop kora-service kora-dashboard
   ```
3. In PowerShell **on the PC**, from your Kora folder:
   ```
   scp -i $env:USERPROFILE\.ssh\kora.key data\trades.db ubuntu@YOUR_SERVER_IP:~/kora/data/trades.db
   ```
4. On the server, start Kora again:
   ```
   sudo systemctl start kora-service kora-dashboard
   ```

## 6. Set up the sync agent on your PC

You need a copy of Kora on the PC for this (the agent lives in it). If you
don't have one, open PowerShell and run:

```
cd $env:USERPROFILE; git clone https://github.com/TrexxHead/Trade-Analysis-Agent.git Kora; cd Kora; python -m pip install -r requirements.txt
```

Then:

1. Open `.env` in the Kora folder (create it from `.env.example` if missing)
   and paste the two lines from step 4:
   ```
   KORA_CLOUD_URL=https://your-address
   KORA_SYNC_TOKEN=the-long-value-the-script-printed
   ```
2. With MT5 open and logged in, test it:
   ```
   python scripts\sync_agent.py --once --days 365
   ```
   You should see `synced account + N trades`. The hub's sidebar now shows
   your MT5 login and "synced just now".
3. **Make it start automatically:** double-click **`install_sync_agent.bat`**.
   From then on it runs hidden whenever you log in to Windows. Its log is
   `sync_agent.log`. To see it working in a window instead, use
   `run_sync_agent.bat`.
4. **Stop running the local Kora service on the PC** (`run_kora.bat`, and any
   Task Scheduler entry for it). The cloud sends alerts and briefs now, and
   running both would send each alert twice, and only one copy can answer your
   Telegram messages. The local dashboard is no longer
   needed either; use the cloud address everywhere.

## 7. Install it on your phone

- **iPhone (Safari):** open your address → sign in → **Share** → **Add to
  Home Screen**.
- **Android (Chrome):** open your address → sign in → **⋮** → **Install app**
  (or *Add to Home screen*).

It opens full-screen with Kora's icon, like an app. You stay signed in for 30
days.

---

## Everyday use

| Want to… | Do this |
|---|---|
| Get the newest Kora features | `ssh` in, then `cd ~/kora && bash deploy/update.sh` |
| See if Kora is running | `systemctl status kora-service kora-dashboard` |
| Watch Kora think | `journalctl -u kora-service -f` (Ctrl+C to stop) |
| Back up the database | `bash deploy/backup_db.sh` (add the cron line inside it for daily backups) |
| Change the password | `nano ~/kora/.env` → edit `DASHBOARD_PASSWORD` → `sudo systemctl restart kora-dashboard` |
| Change the sync token | Edit `KORA_SYNC_TOKEN` in **both** `.env` files, restart `kora-dashboard`, rerun the PC agent |

## Troubleshooting

- **The address doesn't load:** check the Ingress Rule (step 1.3), that DNS
  points at the right IP (`nslookup your-address`), and Caddy's log:
  `journalctl -u caddy -n 50`.
- **"bad sync token" on the PC:** `KORA_SYNC_TOKEN` must match the server's
  exactly, with no spaces or quotes.
- **Sidebar says "synced 3h ago" while the PC is on:** is MT5 open and logged
  in? Read `sync_agent.log` in the Kora folder on the PC.
- **Prices differ slightly from MT5:** with the PC off, the cloud reads Deriv's
  public feed, which can sit a few points away from your MT5 server's quotes.
  Setups and levels are unaffected; positions use the synced MT5 values.

## Security notes

- The hub only listens on `127.0.0.1` on the server. The only way in from
  outside is Caddy over HTTPS, and every page needs your password.
- Session cookies are HTTPS-only. The sync endpoint accepts nothing without
  the secret token and never reaches MT5 itself. Kora can't trade; the agent
  only reads your terminal.
- `.env` (password, token, API key) and `data/trades.db` are never committed
  to git. This repository is **public**, so never paste secrets into issues
  or commits.
