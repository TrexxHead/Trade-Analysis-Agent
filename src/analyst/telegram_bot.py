"""Talk to Kora through your Telegram bot, like a personal assistant.

Runs inside the Kora service (scripts/run_kora.py) and long-polls Telegram
for messages. It ONLY answers your own chat (TELEGRAM_CHAT_ID); messages
from anyone else are ignored, so finding your bot gives a stranger nothing.

Commands (also shown in Telegram's menu):
  /brief       the brief, right now
  /positions   your open trades with Kora's next step for each
  /setups      the best setups on the board
  /focus       today's 1% focus, streak and what she's learned
  /chart XAUUSD   chart snapshot (MT5 + Kora) for an instrument
  /mute 2      no alerts for 2 hours (urgent close-now calls still come)
  /unmute
  /help
Anything else is a normal question: "should I hold my gold buy?",
"what's the play on V75 today?", "how did I do this week?". With an
Anthropic key Claude answers (Haiku); without one Kora answers from her
own analysis.

Only one copy of Kora may poll the bot. If you run Kora both on your PC and
on the cloud server, set KORA_TELEGRAM_CHAT=0 in one of the .env files.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from src.analyst import notify

COMMANDS = [("ltf", "Lower timeframes (M15/M5/M1), e.g. /ltf XAUUSD"), ("zone", "Today's XAUUSD 5 AM zone and bias"),
            ("report", "Tonight's night brief, right now"), ("week", "This week's recap (Saturday-night format)"), ("strategies", "Your strategies, scanned live"),
            ("lab", "Kora's own research: what she invented and tested"),
            ("brief", "The brief, right now"), ("positions", "Your open trades + next step"),
            ("setups", "Best setups on the board, with their decision"), ("status", "Health, and why nothing is eligible"),
            ("focus", "Today's 1% focus and streak"), ("feedback", "Tell Kora something, e.g. /feedback unclear the gold stop"),
            ("chart", "Chart snapshot, e.g. /chart XAUUSD"), ("mute", "Pause alerts, e.g. /mute 2 (hours)"),
            ("unmute", "Resume alerts"), ("pause", "Hold new setup alerts until you resume, e.g. /pause news week"),
            ("resume", "Lift a pause you set here, e.g. /resume news done"), ("help", "What I can do")]
_started = False


def enabled() -> bool:
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")) and \
        os.environ.get("KORA_TELEGRAM_CHAT", "1") != "0"


def _api(method: str, params: dict | None = None, timeout: float = 35) -> dict:
    url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{method}"
    data = json.dumps(params or {}).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", "User-Agent": "kora-terminal/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def reply(text_html: str, photos=None) -> None:
    plain = re.sub(r"<[^>]+>", "", text_html)
    try:
        notify._telegram(plain, text_html, photos)
    except Exception as e:
        print(f"telegram reply failed: {e}", file=sys.stderr)
        try:
            notify._telegram(plain, None, None)
        except Exception:
            pass


# ------------------------------------------------------------------ answers
def _conn():
    from src.store.db import kora_connection
    return kora_connection()


def cmd_help() -> str:
    lines = ["<b>Hi, I'm Kora.</b> Ask me anything about the markets, your positions or your trading. Or use:"]
    lines += [f"/{c} - {notify.esc(d)}" for c, d in COMMANDS]
    lines.append("<i>I analyse and advise; I never place trades.</i>")
    return "\n".join(lines)


def cmd_brief() -> tuple[str, list | None]:
    from src.analyst import briefing
    conn = _conn()
    text = briefing.build(conn)
    return notify.text_to_html(text), None


def cmd_positions() -> str:
    from src.analyst import position_watch as PW
    from src.store.db import kv_get, latest_analyses
    from src.store import accounts
    conn = _conn()
    pos = accounts.all_positions(conn)
    if not pos:
        return "No open positions. Flat is a position too. /setups shows what I'd look at."
    reps = latest_analyses(conn)
    st = kv_get(conn, "position_watch", {}) or {}
    out = []
    for p in pos:
        a = PW.assess(p, reps.get(p.get("code")), None, [], st.get(str(p["id"]), {}))
        out.append(PW.message(p, a).replace("\n<i>Your decision, your execution.</i>", ""))
    sync = kv_get(conn, "account_sync")
    tail = ""
    if sync and sync.get("at"):
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(sync["at"])).total_seconds() / 60
        if age > 3:
            tail = f"\n\n<i>Account last synced {age:.0f} min ago - figures may be out of date.</i>"
    return "\n\n".join(out) + tail + "\n<i>Your decision, your execution.</i>"


def cmd_setups() -> str:
    from src.analyst import style as SY
    from src.analyst.config import get_settings
    from src.store.db import latest_analyses
    conn = _conn()
    s = get_settings(conn)
    rows = sorted(((r, c) for r in latest_analyses(conn).values() for c in (r.get("candidates") or [])[:1] if c["confidence"] >= 50),
                  key=lambda rc: -(rc[1].get("rating") or 0))
    if not rows:
        return "Nothing worth trading on the board right now. I'll message you when something lines up."
    out = ["<b>Best on the board</b>"]
    for r, c in rows[:5]:
        d = r.get("digits", 2)
        side = "BUY" if c["direction"] == "long" else "SELL"
        ok = bool((c.get("decision") or {}).get("actionable"))
        lv = (f"Entry <b>{c['entry']:,.{d}f}</b> · SL <b>{c['stop']:,.{d}f}</b> · TP1 {c['tp1']:,.{d}f} ({c['rr1']}R) · TP2 {c['tp2']:,.{d}f} ({c['rr2']}R)"
              if ok else f"<i>Hypothetical levels, not approved (not an entry instruction):</i> entry {c['entry']:,.{d}f} · "
                         f"SL {c['stop']:,.{d}f} · TP1 {c['tp1']:,.{d}f}")
        out.append(f"\n<b>{r['code']} {side}</b> · {SY.style_of(c)} ({c['timeframe']}) · {c['grade']}-grade · score {c['confidence']}\n"
                   f"{lv}\n"
                   f"{notify.esc(SY.call(c, s.get('min_rr', 2.0), s.get('appetite', 'bold')))}\n"
                   + _decision_line(c))
    out.append("\nOnly <b>Eligible for review</b> is for your live account; everything else is watch / demo only. "
               "Send /chart CODE for a picture, /status for why.")
    return "\n".join(out)


def _decision_line(c: dict) -> str:
    d = c.get("decision") or {}
    if not d:
        return "<i>Decision: not checked yet - treat as watch only.</i>"
    icon = "✅" if d.get("actionable") else "⛔"
    why = next((r["message"] for r in d.get("reasons") or []), "")
    return f"{icon} <b>{notify.esc(d.get('label') or d.get('status'))}</b>" + (f" - {notify.esc(why)}" if why else "")


FB_WORDS = {"helpful": "helpful", "useful": "helpful", "good": "helpful", "unclear": "unclear", "confusing": "unclear",
            "incorrect": "incorrect", "wrong": "incorrect", "missed": "missed_setup", "disagree": "disagree", "idea": "idea",
            "bug": "bug", "broken": "bug"}
FB_BUTTONS = [("👍 Helpful", "h", "helpful"), ("❓ Unclear", "u", "unclear"), ("✖ Wrong", "i", "incorrect"), ("🙅 Disagree", "d", "disagree")]


def cmd_feedback(arg: str) -> str:
    """/feedback [kind] note - kept word for word in the hub's Feedback page."""
    from src.analyst import knowledge
    from src.feedback import store as FB
    text = (arg or "").strip()
    if not text:
        return ("Tell me what to improve: <code>/feedback your note</code>. Start with a kind if you like: "
                "helpful, unclear, wrong, missed, disagree, idea or bug - e.g. <code>/feedback unclear why gold was watch-only</code>.")
    first = text.split()[0].lower().strip(":,.")
    cat = FB_WORDS.get(first)
    note = text[len(text.split()[0]):].strip() if cat else text
    codes = knowledge.mentioned_codes(note)
    item = FB.capture(_conn(), cat or "idea", note, origin="telegram", code=codes[0] if codes else None)
    return (f"Logged as <b>{FB.CATEGORIES[item['category']].lower()}</b> ({item['capture_id']}). "
            "Your words are kept exactly as sent; you'll find it under Feedback in the hub.")


def feedback_markup(signal_id: str | None) -> dict | None:
    if not signal_id:
        return None
    return {"inline_keyboard": [[{"text": t, "callback_data": f"k:{signal_id}:{c}"} for t, c, _ in FB_BUTTONS]]}


def cmd_pause(arg: str) -> str:
    """Tightening is safe from chat: hold new setup alerts (position warnings keep coming)."""
    from src.governance import pause as PZ
    try:
        PZ.pause(_conn(), PZ.GLOBAL, arg.strip() or "paused from Telegram", actor="telegram")
    except PZ.PauseError as e:
        return notify.esc(str(e))
    return ("⏸ New setup alerts are paused. Kora keeps scanning and recording, and warnings about your open positions still "
            "come through. /resume &lt;reason&gt; to lift it (an emergency pause set in the hub can only be lifted there).")


def cmd_resume(arg: str) -> str:
    from src.governance import pause as PZ
    try:
        PZ.resume(_conn(), PZ.GLOBAL, arg.strip() or "resumed from Telegram", actor="telegram")
    except PZ.PauseError as e:
        return notify.esc(str(e))
    return "▶ Setup alerts resumed. Every setup is re-checked against all the gates before anything is sent."


def cmd_status() -> str:
    """Read-only: service health, decision counts and what is approved. Approving happens only in the hub."""
    from src.governance import ledger as GL
    from src.governance import policy as GP
    from src.ops import health as HL
    conn = _conn()
    h = HL.health(conn)
    out = [f"<b>Kora status: {h['state'].upper()}</b>"]
    if h["problems"]:
        out.append("⚠ " + notify.esc(" · ".join(h["problems"])) + " (decisions fail closed until this clears)")
    bk = h.get("backup") or {}
    out.append(f"Backup: {'%.1fh ago' % bk['age_h'] if bk.get('age_h') is not None else 'none yet'}"
               f"{' · encrypted' if bk.get('encrypted') else ''}")
    from src.governance import pause as PZ
    for p in PZ.active(conn):
        out.append("⏸ " + notify.esc(PZ.describe(p)))
    GL.ensure(conn)
    from src.governance import lifecycle as LC
    approved = [sc for (sc,) in conn.execute("SELECT DISTINCT scope FROM gov_lifecycle_events")
                if LC.state(conn, sc)["state"] == GP.APPROVED and not LC.approval_problems(conn, sc)]
    out.append(f"Approved setups: {', '.join(notify.esc(a) for a in approved) if approved else 'none yet'}")
    counts: dict = {}
    for d in GL.decisions(conn, limit=200):
        counts[d["status"]] = counts.get(d["status"], 0) + 1
    if counts:
        out.append("Recent decisions: " + " · ".join(f"{GP.LABEL.get(k, k)} {v}" for k, v in counts.items()))
    out.append(f"<i>Policy {GP.POLICY_VERSION} · simulator {h['engine_version']}. Approvals happen only in the hub "
               "(Strategy Lab → Approvals), never from chat.</i>")
    return "\n".join(out)


def cmd_strategies() -> str:
    from src.analyst import strategy_watch as SW
    from src.store.db import kv_get
    conn = _conn()
    st = sorted((kv_get(conn, SW.STATE, {}) or {}).values(), key=lambda e: (e.get("signal") is None, e["name"], e["code"]))
    if not st:
        return "No scans yet. I scan your saved strategies every cycle once Kora is running."
    out = ["<b>🧪 Your strategies</b>"]
    for e in st[:12]:
        if e.get("signal"):
            out.append("\n" + SW.message(e).replace("\n<i>Your strategy, your decision.</i>", ""))
        else:
            out.append(f"\n<b>{notify.esc(e['name'])}</b> · {e['code']} {e['tf']}: {notify.esc(e.get('text', ''))}")
    return "\n".join(out)


def cmd_lab() -> str:
    from src.analyst import autopilot as AP
    from src.store.db import kv_get
    conn = _conn()
    last = (kv_get(conn, AP.KEY_LOG, {}) or {}).get("last") or {}
    out = ["<b>🔬 Kora's lab</b>"]
    if last.get("at"):
        out.append(f"Last run {last['at'][:16].replace('T', ' ')} UTC: {last.get('tried', 0)} ideas → {last.get('discovery', 0)} discovery → "
                   f"{last.get('robust', 0)} robust → {last.get('validated', 0)} validated → {len(last.get('born') or [])} born.")
    else:
        out.append("The lab hasn't run yet. It runs once a day while Kora is running.")
    act = AP.active(conn)
    for s in act[:10]:
        f = s.get("forward") or {}
        out.append(f"\n<b>{s['code']} {s['tf']}</b> · {s['status']} · {notify.esc(s.get('label', ''))}\n"
                   f"holdout {s['evidence']['holdout']['expectancy']:+.2f}R/{s['evidence']['holdout']['n']} · "
                   f"forward {f.get('n', 0)} trades {f.get('avg_r', 0):+.2f}R")
    if not act:
        out.append("No Kora-made strategies are active yet.")
    return "\n".join(out)


def cmd_zone() -> str:
    from src.analyst import smc
    from src.analyst import strategy_fixes as F
    from src.analyst.config import by_code
    from src.live.sources import fetch_candles_sync
    from src.store.db import kv_get
    try:
        c = fetch_candles_sync(by_code()["XAUUSD"], "M15", 200, (kv_get(_conn(), "heartbeat") or {}).get("source"))
        z = smc.zone_today(c[:-1], F.GOLD_DAILY["params"])
    except Exception as e:
        return f"Couldn't read the XAUUSD zone right now ({notify.esc(str(e))[:80]})."
    return "<b>XAUUSD · 5 AM zone</b>\n" + notify.esc((z or {}).get("text", "No data yet."))


def cmd_focus() -> str:
    from src.analyst import growth
    conn = _conn()
    adv = growth.advice_lines(conn)
    parts = ["<b>📈 1% better today</b>"]
    if adv["focus"]:
        parts.append(notify.esc(adv["focus"]))
    if adv["yesterday"]:
        parts.append(notify.esc(adv["yesterday"]))
    parts += [notify.esc(x) for x in adv["learned"][:3]]
    if adv["kora"]:
        parts += ["", "<b>🤖 Me</b>"] + [notify.esc(x) for x in adv["kora"]]
    return "\n".join(parts)


def cmd_chart(arg: str):
    from src.analyst import snapshot
    from src.analyst.config import by_code, get_settings
    from src.store.db import latest_analyses
    conn = _conn()
    code = (arg or "").strip().upper()
    reps = latest_analyses(conn)
    if not code:
        best = max((r for r in reps.values() if r.get("candidates")), key=lambda r: r["candidates"][0]["confidence"], default=None)
        code = best["code"] if best else ""
    if code not in by_code() or code not in reps:
        return f"I don't have {notify.esc(code) or 'that'} analysed. Try one of: {', '.join(sorted(reps))}.", None
    rep = reps[code]
    cand = (rep.get("candidates") or [None])[0]
    pics = snapshot.photos_for(rep, cand, None, get_settings(conn))
    cap = f"<b>{code}</b> · {rep['bias']} · conviction {rep['confidence']}"
    if cand:
        cap += "\n" + notify.setup_message_html(rep, cand)
    else:
        cap += f"\n{notify.esc(rep.get('headline') or rep['verdict'])}"
    return cap, pics or None


def cmd_mute(arg: str) -> str:
    from src.store.db import kv_set
    try:
        hours = max(0.25, min(48.0, float(arg or 2)))
    except ValueError:
        hours = 2.0
    until = datetime.now(timezone.utc) + timedelta(hours=hours)
    kv_set(_conn(), "notify_mute", until.isoformat())
    return f"🔕 Muted until {until.astimezone().strftime('%H:%M')}. I'll still message you if a position needs closing. /unmute to resume."


def cmd_unmute() -> str:
    conn = _conn()
    conn.execute("DELETE FROM kv WHERE key = 'notify_mute'")
    conn.commit()
    return "🔔 Alerts back on."


def chat(text: str) -> str:
    """Free-text question -> Claude (with your full context), or Kora's offline answer."""
    from src.analyst import growth, llm
    from src.store.db import kv_get, kv_set
    conn = _conn()
    growth.log_question(conn, text, growth.topic_of(text))
    hist = (kv_get(conn, "tg_history", []) or [])[-10:]
    hist.append({"role": "user", "text": text})
    q = text.lower()
    answer = None
    if llm.available():
        try:
            from src.dashboard.app import _chat_context
            ctx = _chat_context(conn, text)
        except Exception as e:
            print(f"telegram context failed: {e}", file=sys.stderr)
            ctx = growth.context_for_llm(conn)
        ctx["channel"] = "Telegram chat on the user's phone: keep it short (under 120 words), plain text, no markdown."
        answer = llm.chat(ctx, hist)
        answer = notify.esc(answer) if answer else None
    if not answer:
        from src.analyst import knowledge
        if knowledge.wants_ltf(q):
            from src.analyst import ltf
            answer = ltf.text((knowledge.mentioned_codes(text) or ["XAUUSD"])[0], html=True)
        elif "zone" in q or "5am" in q.replace(" ", ""):
            answer = cmd_zone()
        elif re.search(r"position|my trade|hold|close|partial", q):
            answer = cmd_positions()
        elif re.search(r"setup|trade today|play|opportunit|what.*(buy|sell)", q):
            answer = cmd_setups()
        elif re.search(r"habit|improv|focus|better|doing|kaizen|mistake", q):
            answer = cmd_focus()
        elif re.search(r"brief|summary|overview", q):
            answer = cmd_brief()[0]
        else:
            answer = ("I can answer that properly once Claude is switched on (ANTHROPIC_API_KEY in .env). "
                      "Meanwhile try /positions, /setups, /focus, /brief or /chart XAUUSD.")
    hist.append({"role": "assistant", "text": re.sub(r"<[^>]+>", "", answer)[:1500]})
    kv_set(conn, "tg_history", hist[-12:])
    return answer


def handle(text: str) -> None:
    text = (text or "").strip()
    if not text:
        return
    m = re.match(r"^/(\w+)(?:@\w+)?\s*(.*)$", text, re.S)
    cmd, arg = (m.group(1).lower(), m.group(2)) if m else (None, text)
    try:
        if cmd in ("start", "help"):
            reply(cmd_help())
        elif cmd == "brief":
            from src.analyst import briefing
            html, _ = cmd_brief()
            reply(html, briefing.focus_snapshot(_conn()))
        elif cmd == "positions":
            reply(cmd_positions())
        elif cmd == "ltf":
            from src.analyst import knowledge, ltf
            code = (knowledge.mentioned_codes(arg) or ["XAUUSD"])[0]
            reply(ltf.text(code, html=True))
        elif cmd == "zone":
            reply(cmd_zone())
        elif cmd == "report":
            from src.analyst import briefing
            reply(notify.text_to_html(briefing.build(_conn(), kind="night")))
        elif cmd == "week":
            from src.analyst import briefing
            reply(notify.text_to_html(briefing.build_weekly(_conn())))
        elif cmd == "strategies":
            reply(cmd_strategies())
        elif cmd == "lab":
            reply(cmd_lab())
        elif cmd == "setups":
            reply(cmd_setups())
        elif cmd == "focus":
            reply(cmd_focus())
        elif cmd == "status":
            reply(cmd_status())
        elif cmd == "feedback":
            reply(cmd_feedback(arg))
        elif cmd == "chart":
            cap, pics = cmd_chart(arg)
            reply(cap, pics)
        elif cmd == "mute":
            reply(cmd_mute(arg))
        elif cmd == "unmute":
            reply(cmd_unmute())
        elif cmd == "pause":
            reply(cmd_pause(arg))
        elif cmd == "resume":
            reply(cmd_resume(arg))
        elif cmd:
            reply(f"I don't know /{notify.esc(cmd)}. " + cmd_help())
        else:
            reply(chat(text))
    except Exception as e:
        print(f"telegram command failed: {e}", file=sys.stderr)
        reply("Something went wrong on my side answering that. Try again in a moment.")


def handle_callback(cq: dict) -> None:
    """A tap on a brief's live / demo / skip button."""
    from src.analyst import follow as FW
    data = str(cq.get("data") or "")
    note = ""
    try:
        if data.startswith("k:") and data.count(":") == 2:          # feedback on an alert
            import hashlib
            from src.feedback import store as FB
            from src.governance import ledger as GL
            _, sid, c = data.split(":")
            cat = {k: v for _, k, v in FB_BUTTONS}.get(c)
            conn = _conn()
            sig = GL.get_signal(conn, sid) or {}
            if cat:
                cap = "fb_" + hashlib.sha1(f"{sid}|{cq.get('id')}".encode()).hexdigest()[:12]   # a retried tap is one record
                FB.capture(conn, cat, "", origin="telegram", target_kind="alert", signal_id=sid, code=sig.get("code"),
                           capture_id=cap)
                note = f"Thanks - logged as {FB.CATEGORIES[cat].lower()}. Add detail any time with /feedback."
                msg = cq.get("message") or {}
                if msg.get("message_id"):
                    new = {"inline_keyboard": [[{"text": ("✓ " if k == c else "") + t, "callback_data": f"k:{sid}:{k}"}
                                                for t, k, _ in FB_BUTTONS]]}
                    _api("editMessageReplyMarkup", {"chat_id": msg["chat"]["id"], "message_id": msg["message_id"], "reply_markup": new},
                         timeout=15)
        elif data.startswith("f:") and data.count(":") == 2:
            _, sid, act = data.split(":")
            conn = _conn()
            msg = cq.get("message") or {}
            markup = msg.get("reply_markup") or {}
            if act == "u":
                r = FW.by_id(conn, sid)
                new = FW.undo_keyboard(markup, sid, f"{r['code']} {'BUY' if r['direction'] == 'long' else 'SELL'}") if r else markup
                note = "Pick again."
            else:
                r = FW.respond(conn, sid, act)
                if not r:
                    note = "That suggestion has expired."
                    new = markup
                else:
                    note = f"Logged: {r['code']} {'BUY' if r['direction'] == 'long' else 'SELL'} - you {FW.LABEL[r['response']]}."
                    new = FW.mark_keyboard(markup, sid, r["response"])
            if msg.get("message_id") and new != markup:
                _api("editMessageReplyMarkup", {"chat_id": msg["chat"]["id"], "message_id": msg["message_id"], "reply_markup": new}, timeout=15)
    except Exception as e:
        print(f"telegram button failed: {e}", file=sys.stderr)
        note = "Couldn't log that - try again."
    try:
        _api("answerCallbackQuery", {"callback_query_id": cq.get("id"), "text": note[:190]}, timeout=15)
    except Exception:
        pass


# ------------------------------------------------------------------ polling
def poll_forever() -> None:
    from src.store.db import kv_get, kv_set
    chat_id = str(os.environ["TELEGRAM_CHAT_ID"]).strip()
    try:
        _api("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in COMMANDS]}, timeout=15)
    except Exception as e:
        print(f"telegram setMyCommands failed: {e}", file=sys.stderr)
    offset = kv_get(_conn(), "tg_offset") or 0
    backoff = 5
    print("Telegram assistant listening - message your bot to talk to Kora.")
    while True:
        try:
            res = _api("getUpdates", {"offset": offset, "timeout": 25, "allowed_updates": ["message", "callback_query"]}, timeout=40)
            backoff = 5
            for u in res.get("result", []):
                offset = u["update_id"] + 1
                kv_set(_conn(), "tg_offset", offset)
                cq = u.get("callback_query")
                if cq:
                    if str(((cq.get("message") or {}).get("chat") or {}).get("id")) == chat_id:
                        handle_callback(cq)
                    continue
                msg = u.get("message") or {}
                if str((msg.get("chat") or {}).get("id")) != chat_id:
                    continue        # not you: ignore silently
                if msg.get("text"):
                    try:
                        _api("sendChatAction", {"chat_id": chat_id, "action": "typing"}, timeout=10)
                    except Exception:
                        pass
                    handle(msg["text"])
        except urllib.error.HTTPError as e:
            if e.code == 409:
                print("Telegram: another copy of Kora is already polling this bot (PC and cloud?). "
                      "Set KORA_TELEGRAM_CHAT=0 in one of them. Retrying in 5 min.", file=sys.stderr)
                time.sleep(300)
            else:
                print(f"Telegram poll error {e.code}; retrying in {backoff}s", file=sys.stderr)
                time.sleep(backoff)
                backoff = min(backoff * 2, 300)
        except Exception as e:
            print(f"Telegram poll failed: {e}; retrying in {backoff}s", file=sys.stderr)
            time.sleep(backoff)
            backoff = min(backoff * 2, 300)


def start_in_background() -> bool:
    global _started
    if _started or not enabled():
        return False
    _started = True
    threading.Thread(target=poll_forever, name="kora-telegram", daemon=True).start()
    return True
