# Alerts and the daily brief: free setup

Kora sends two kinds of message to every channel you configure:
- **Alerts:** A/B-grade setups, high-impact news 15 minutes out, positions with no stop.
- **The brief:** your account, the whole board with Kora's plans, today's
  red-folder news and Kora's track record. Sent at the times set in
  **Settings → Daily brief** (default 07:00 and 13:00, your PC's local time).
  **Send a brief now** sends one immediately.

All four channels below are free. Use one or several. After editing `.env`,
restart Kora and the dashboard.

## Telegram (recommended)
1. In Telegram, open **@BotFather**, send `/newbot`, pick a name and a
   username ending in `bot`. Copy the **token** it gives you.
2. Open your new bot and send it any message (e.g. "hi").
3. In a browser, open
   `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates`. Find `"chat":{"id":`
   followed by a number. That number is your **chat id**.
4. Add to `.env`:
   ```
   TELEGRAM_BOT_TOKEN=123456:ABC...
   TELEGRAM_CHAT_ID=123456789
   ```

**What Telegram alerts look like:** each setup alert arrives as a **chart
snapshot** (candles, entry, stop, TP1/TP2, the risk/reward boxes and nearby
key levels), with the important figures in bold underneath: direction, grade,
confidence, entry, stop, targets, lot size and dollar risk. The brief bolds
its headers, instruments and levels, and includes a chart of the day's top
setup. Turn the pictures off in **Settings → Notifications → Chart snapshots**.
Email gets the same chart as an attachment.

### Add your real MT5 chart to alerts (KoraSnap EA, 2 minutes)

With this, each alert is an album of **two pictures**: your own MT5 chart
(your template and indicators) with Kora's entry, stop and targets drawn on
it, and Kora's chart of the same setup, so you can compare them side by side.
The EA only takes screenshots. It has no trading code, so **Algo Trading can
stay off**.

1. In MT5: **File → Open Data Folder**. Go into `MQL5\Experts`.
2. Copy `mql5\KoraSnap.mq5` from your Kora folder into that `Experts` folder.
3. Back in MT5, press **F4** (MetaEditor), find **KoraSnap** under *Experts*,
   open it and press **F7** (Compile). It should say *0 errors*. Close MetaEditor.
4. In MT5's **Navigator** (Ctrl+N) → *Expert Advisors* → right-click →
   **Refresh**, then drag **KoraSnap** onto **any** chart and click **OK**. Leave
   that chart open; minimised is fine.
   - Optional: to make the screenshots use your own look (e.g. your EMA/Stoch
     setup), save it as a template (*right-click chart → Templates → Save
     Template*, e.g. `Kora`) and type `Kora.tpl` in the EA's **Template** input.
5. Test: **Settings → Notifications → Send test alert** in the hub. You should
   get both pictures.

If the EA isn't running, alerts still arrive with Kora's chart only. Kora
waits up to 9 seconds for the EA, then stops asking for 10 minutes. Turn the
MT5 picture off with **Settings → Notifications → MT5 chart snapshots**.

## Live + demo accounts

Kora reads both accounts, analyses and journals both, and badges everything
**LIVE** or **DEMO**: journal cards, trade history, open positions, the
sidebar, position alerts ("DEMO · POSITION …") and the brief. Your live
account stays the main one (balance, equity curve, sizing, risk limits).
The demo is shown alongside it. The journal has a *Live + demo / Live only /
Demo only* filter, and Kora's habit learning compares the two ("you win 61%
on demo vs 38% live").

Use the demo to test Kora's features safely: position alerts, partial and
close calls, Telegram commands, and her setups, all without risking money.

**One MT5 window only shows one account at a time**, so to watch both at once
you need MT5 installed twice:

1. Run the Deriv MT5 installer again. Click **Settings** on its first screen and
   choose a different folder, e.g. `C:\Program Files\MetaTrader 5 Demo`.
2. Open that second MT5, log into your **demo** account and tick *Save password*.
   Keep your first MT5 on your **live** account.
3. Add both paths to `.env` (right-click each MT5 shortcut → *Open file location*
   to find `terminal64.exe`):
   ```
   MT5_PATH=C:\Program Files\MetaTrader 5\terminal64.exe
   MT5_DEMO_PATH=C:\Program Files\MetaTrader 5 Demo\terminal64.exe
   ```
4. Double-click **`run_demo_mirror.bat`** (`update_kora.bat` starts it for you
   from now on). The sidebar shows a **DEMO** line within a few seconds.

With only one MT5 install, Kora still badges whichever account that window is
logged into, and the trade history from both builds up in the journal.

## Your strategies, scanned live

Every strategy you save in Strategy Lab is scanned by Kora **every cycle**,
on the instruments you assigned it (or your whole watchlist if none),
whatever the per-instrument mode. When one signals you get a 🧪 message with
**Kora's take**:
- does her own read agree?
- does it pay 2:1?
- is price in a bad spot?
- what has this exact strategy done on this instrument, in the backtest and live?
- is there a better exit in testing?

Every signal is forward-tested like her own plans, so each strategy builds a
live record. See them on the **Kora Agent** page ("Your strategies, scanned
live"), in the brief, or with `/strategies` on Telegram. Switch the messages
off under Settings → Notifications → *Your strategies*.

## Evening report (20:00)

Every evening Kora sends:
- 🧠 **What she learned today:** her plans resolved, lessons from your
  journal, new or fading habits, recalibration and research.
- 📈 **How she got better:** recent vs earlier plans, week-on-week, and what she changed.
- 🧪 **Your strategies:** signals, live record, and suggestions such as
  "trailing stop tested better" or "pause it on V75".
- 👤 **You today:** trades, P&L, focus and streak.
- 🛠 **Dashboard & platform notes:** based on what actually happened, e.g. slow
  pages, sections you haven't used, the EA not answering, sync or feed
  problems, too many alerts, empty journal sheets.

Change the time in Settings → Notifications. Past reports are on the
**Growth** page (with Preview / Send now), and `/report` on Telegram sends
one on demand.

## Talk to Kora on Telegram

Once Telegram alerts work, your bot is also a two-way assistant. Message it
like a person ("should I hold my gold buy?", "what's the play on V75 today?")
or use the menu commands:

| Command | What you get |
|---|---|
| `/ltf XAUUSD` | lower timeframes (M15 / M5 / M1): trend, structure, momentum, VWAP, and whether they agree with her H1/H4 read |
| `/zone` | today's XAUUSD 5 AM zone and the day's bias |
| `/report` | today's evening report, now |
| `/strategies` | your strategies, scanned live, with Kora's take |
| `/positions` | each open trade with Kora's next step (hold / protect / partial / tighten / close) |
| `/setups` | the best setups now, with style, levels and her call |
| `/brief` | the full brief, right now |
| `/focus` | today's 1% focus, your streak, what she's learned |
| `/chart XAUUSD` | chart snapshot (MT5 + Kora) |
| `/mute 2` / `/unmute` | pause alerts for 2 hours (close-now calls still come) |

She only answers **your** chat (`TELEGRAM_CHAT_ID`). Messages from anyone
else who finds the bot are ignored. Free-text answers use Claude (Haiku)
when `ANTHROPIC_API_KEY` is set; without it she answers from her own
analysis. It runs inside `run_kora`, so Kora must be running. If Kora runs on
both the PC and the cloud server, add `KORA_TELEGRAM_CHAT=0` to one `.env`
so only one copy answers.

## Position manager

While you have trades open, Kora checks them every minute: R multiple,
profit given back, her current read of the market, structure breaks against
you, levels in the way of your target, news in the next 45 minutes, and
Boom/Crash spike risk. She messages **only when the next step changes**:

- 👀 once when she spots a new position (whether it agrees with her read, stop or no stop)
- 🟡 **Protect**: +1R with the full loss still at risk → stop to breakeven
- 🟠 **Take partial / Tighten**: profit running into a level, news coming, or a turn in the market
- 🔴 **Close**: losing and the market has turned, or a winner giving it all back

No message means hold. Close-now calls come through even in quiet hours.

## Fewer, better alerts (default)

**Settings → Notifications** now starts in **Focused mode**:
- At most **one setup alert per scan**: the best A-grade one. Others forming
  are listed in one line underneath.
- The **same market and direction won't alert again for 6 hours**.
- **Max 4 setup alerts a day.**
- **Quiet hours 22:00–07:00.** Only urgent position calls get through.
- Market-structure and watch-list alerts are **off** (they were the noisiest).
  Turn them back on if you want them.

Every message starts with what it is: 🟢 setup, 🟡🟠🔴 your position,
📰 news, ☀️ brief. All the limits can be changed in Settings.

## Keeping Kora working while you're away

**Kora can't run while the laptop is asleep.** Sleep pauses every program: MT5
disconnects and no analysis or alerts happen until it wakes. A **screen that's
off is fine**, though. Kora keeps working with the display dark.

Kora now stops Windows going to sleep **by itself** while `run_kora` is
running, the same way a video player does. The screen still switches off.
Set `KORA_KEEP_AWAKE=0` in `.env` if you don't want that. It can't override
closing the lid or a dead battery, so set these (Windows 11):

1. **Settings → System → Power & battery → Screen, sleep & hibernate timeouts**:
   - *Plugged in, turn off my screen after:* whatever you like (e.g. 10 minutes)
   - *Plugged in, put my device to sleep after:* **Never**
2. **Lid:** Start → type **"Change what closing the lid does"** → *When I close
   the lid*, **Plugged in: Do nothing** → Save changes.
3. **Keep it plugged in.** On battery, Windows may sleep anyway when low.
4. **Windows Update restarts:** Settings → Windows Update → Advanced options →
   **Active hours**, so it doesn't restart mid-session. Kora and MT5 should
   start at logon so they come back after any restart (see
   `docs/remote_access.md`, "Keep it running").

For alerts when the laptop is off or travelling with you, use the cloud server
(`docs/cloud_setup.md`).

## ntfy (free push-notification app, no account)
1. Install **ntfy** from the App Store or Google Play.
2. Make up a long, hard-to-guess topic name, e.g. `kora-joseph-7f3k9q2x`.
   Anyone who knows the name can read it, so don't use something obvious.
3. In the app, tap **+** and subscribe to that topic.
4. Add to `.env`:
   ```
   NTFY_TOPIC=kora-joseph-7f3k9q2x
   ```

## Email (Gmail)
1. Turn on 2-Step Verification on your Google account, then create an
   **App password** at https://myaccount.google.com/apppasswords.
2. Add to `.env`:
   ```
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_USER=you@gmail.com
   SMTP_PASSWORD=the-16-character-app-password
   BRIEF_EMAIL_TO=you@gmail.com
   ```
   Outlook/Hotmail: `SMTP_HOST=smtp-mail.outlook.com`, port 587, with an app
   password if your account uses 2-step sign-in.

## Discord (or Slack)
Server settings → Integrations → Webhooks → New webhook → copy the URL:
```
KORA_WEBHOOK_URL=https://discord.com/api/webhooks/...
```

## Check it works
- Settings → Notifications → **Send test alert**
- Settings → Daily brief → **Send a brief now** (or `python scripts/send_brief.py`)

Briefs only go out while Kora (`scripts/run_kora.py`) is running, so have it
start at logon (see `docs/remote_access.md`).
