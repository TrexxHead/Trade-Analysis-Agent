"""Push Kora's findings to you - all free channels, configure any in .env:

    TELEGRAM_BOT_TOKEN=...   TELEGRAM_CHAT_ID=...      Telegram bot
    NTFY_TOPIC=...           (NTFY_SERVER=https://ntfy.sh)  ntfy push app, no account
    SMTP_HOST / SMTP_PORT / SMTP_USER / SMTP_PASSWORD / BRIEF_EMAIL_TO   email
    KORA_WEBHOOK_URL=...     Discord / Slack incoming webhook
    DASHBOARD_PUBLIC_URL=... (optional, adds a link to the full breakdown)

Every alert is de-duplicated (same setup on the same instrument at a
similar entry won't re-alert for 6 hours).
"""
from __future__ import annotations

import html as _html
import json
import os
import re
import uuid
import sys
import urllib.request

from src.store.db import alert_already_sent, mark_alert_sent


def channels() -> list[str]:
    out = []
    if os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"):
        out.append("telegram")
    if os.environ.get("KORA_WEBHOOK_URL"):
        out.append("webhook")
    if os.environ.get("NTFY_TOPIC"):
        out.append("ntfy")
    if os.environ.get("SMTP_HOST") and os.environ.get("SMTP_USER") and os.environ.get("BRIEF_EMAIL_TO"):
        out.append("email")
    return out


def _post(url: str, payload: dict) -> None:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": "kora-terminal/1.0"})
    urllib.request.urlopen(req, timeout=15).read()


def _ntfy(text: str, title: str) -> None:
    server = (os.environ.get("NTFY_SERVER") or "https://ntfy.sh").rstrip("/")
    req = urllib.request.Request(f"{server}/{os.environ['NTFY_TOPIC']}", data=text.encode(),
                                 headers={"Title": title.replace("·", "-").encode("ascii", "ignore").decode(), "Tags": "chart_with_upwards_trend",
                                          "User-Agent": "kora-terminal/1.0"})
    urllib.request.urlopen(req, timeout=15).read()


def _tg(method: str, fields: dict, photo: bytes | None = None) -> None:
    """Telegram Bot API call; multipart when a photo is attached."""
    url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{method}"
    if photo is None:
        _post(url, fields)
        return
    b = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{b}\r\nContent-Disposition: form-data; name="photo"; filename="kora.png"\r\n'
                 f'Content-Type: image/png\r\n\r\n'.encode() + photo + b"\r\n")
    parts.append(f"--{b}--\r\n".encode())
    req = urllib.request.Request(url, data=b"".join(parts), headers={
        "Content-Type": f"multipart/form-data; boundary={b}", "User-Agent": "kora-terminal/1.0"})
    urllib.request.urlopen(req, timeout=30).read()


def _tg_album(chat: str, photos: list[bytes], caption: str, mode: str | None) -> None:
    """Several pictures as one Telegram album (caption under the first)."""
    b = uuid.uuid4().hex
    media = [{"type": "photo", "media": f"attach://p{i}"} for i in range(len(photos))]
    media[0]["caption"] = caption
    if mode:
        media[0]["parse_mode"] = mode
    parts = [f'--{b}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{chat}\r\n'.encode(),
             f'--{b}\r\nContent-Disposition: form-data; name="media"\r\n\r\n'.encode() + json.dumps(media).encode() + b"\r\n"]
    for i, p in enumerate(photos):
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="p{i}"; filename="p{i}.png"\r\n'
                     f'Content-Type: image/png\r\n\r\n'.encode() + p + b"\r\n")
    parts.append(f"--{b}--\r\n".encode())
    req = urllib.request.Request(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMediaGroup",
                                 data=b"".join(parts), headers={"Content-Type": f"multipart/form-data; boundary={b}",
                                                                "User-Agent": "kora-terminal/1.0"})
    urllib.request.urlopen(req, timeout=40).read()


def _telegram(text: str, html: str | None, photo) -> None:
    chat = os.environ["TELEGRAM_CHAT_ID"]
    body, mode = (html, "HTML") if html else (text, None)
    extra = {"parse_mode": mode} if mode else {}
    photos = [p for p in (photo if isinstance(photo, (list, tuple)) else [photo]) if p]
    if len(photos) > 1:
        if mode == "HTML":
            body = body + "\n<i>📷 1: your MT5 chart · 2: Kora's chart</i>"
        cap = body if len(body) <= 1000 else body.split("\n", 1)[0]
        _tg_album(chat, photos[:10], cap, mode)
        if len(body) <= 1000:
            return
        photo = None
    else:
        photo = photos[0] if photos else None
    if photo:
        if len(body) <= 1000:   # Telegram captions max out at 1024 characters
            _tg("sendPhoto", {"chat_id": chat, "caption": body, **extra}, photo)
            return
        first = body.split("\n", 1)[0]
        _tg("sendPhoto", {"chat_id": chat, "caption": first, **extra}, photo)
    chunks, cur = [], ""
    for line in body.split("\n"):    # split on lines so no HTML tag is cut in half
        if len(cur) + len(line) + 1 > 3900:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    chunks.append(cur)
    for c in chunks:
        if c.strip():
            _tg("sendMessage", {"chat_id": chat, "text": c, "disable_web_page_preview": True, **extra})


def send_buttons(text: str, markup: dict | None) -> bool:
    """A short Telegram message carrying inline buttons (e.g. the brief's one-tap follow-through)."""
    if not markup or "telegram" not in channels():
        return False
    try:
        _tg("sendMessage", {"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text, "reply_markup": markup})
        return True
    except Exception as e:
        print(f"telegram buttons failed: {e}", file=sys.stderr)
        return False


def _email(text: str, title: str, photo: bytes | None = None) -> None:
    import smtplib
    from email.message import EmailMessage
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = title, os.environ["SMTP_USER"], os.environ["BRIEF_EMAIL_TO"]
    msg.set_content(text)
    for i, p in enumerate([x for x in (photo if isinstance(photo, (list, tuple)) else [photo]) if x]):
        msg.add_attachment(p, maintype="image", subtype="png", filename=f"kora-chart-{i + 1}.png")
    port = int(os.environ.get("SMTP_PORT") or 587)
    with smtplib.SMTP(os.environ["SMTP_HOST"], port, timeout=20) as s:
        s.starttls()
        s.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASSWORD", ""))
        s.send_message(msg)


def send(text: str, title: str = "Kora", html: str | None = None, photo=None) -> bool:
    """text: plain version (ntfy / webhook / email body). html: Telegram version with <b>bold</b>.
    photo: PNG bytes, or a function returning them (only called if a channel can show it)."""
    ok = False
    chans = channels()
    if callable(photo):
        photo = photo() if ("telegram" in chans or "email" in chans) else None
    if "telegram" in chans:
        try:
            _telegram(text, html, photo)
            ok = True
        except Exception as e:
            print(f"telegram send failed: {e}", file=sys.stderr)
            if html or photo:   # a formatting or image problem shouldn't lose the alert
                try:
                    _telegram(text, None, None)
                    ok = True
                except Exception as e2:
                    print(f"telegram plain retry failed: {e2}", file=sys.stderr)
    if "ntfy" in channels():
        try:
            _ntfy(text, title)
            ok = True
        except Exception as e:
            print(f"ntfy send failed: {e}", file=sys.stderr)
    if "email" in channels():
        try:
            _email(text, title, photo)
            ok = True
        except Exception as e:
            print(f"email send failed: {e}", file=sys.stderr)
    if "webhook" in channels():
        try:
            _post(os.environ["KORA_WEBHOOK_URL"], {"text": text, "content": text[:1990]})
            ok = True
        except Exception as e:
            print(f"webhook send failed: {e}", file=sys.stderr)
    return ok


# ---------------------------------------------------------------- when NOT to message you
def muted_until(conn):
    from datetime import datetime, timezone
    from src.store.db import kv_get
    m = kv_get(conn, "notify_mute")
    try:
        t = datetime.fromisoformat(m) if m else None
    except ValueError:
        return None
    return t if t and t > datetime.now(timezone.utc) else None


def in_quiet_hours(n: dict, now=None) -> bool:
    from datetime import datetime
    if not n.get("quiet", True):
        return False
    now = now or datetime.now().astimezone()
    try:
        a = [int(x) for x in str(n.get("quiet_start", "22:00")).split(":")]
        b = [int(x) for x in str(n.get("quiet_end", "07:00")).split(":")]
    except ValueError:
        return False
    cur, s, e = now.hour * 60 + now.minute, a[0] * 60 + a[1], b[0] * 60 + b[1]
    return (s <= cur < e) if s < e else (cur >= s or cur < e)


def allowed(conn, priority: str = "normal") -> bool:
    """critical (close-now position calls) always goes through; everything else respects mute and quiet hours."""
    if priority == "critical":
        return True
    if muted_until(conn):
        return False
    from src.analyst.config import get_settings
    return not in_quiet_hours(get_settings(conn).get("notify") or {})


def sent_since(conn, like: str, hours: float) -> int:
    from datetime import datetime, timedelta, timezone
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    try:
        return conn.execute("SELECT COUNT(*) FROM alerts_sent WHERE dedupe_key LIKE ? AND sent_at >= ?", (like, since)).fetchone()[0]
    except Exception:
        return 0


def notify_once(conn, key: str, text: str, within_hours: float = 6, html: str | None = None, photo=None,
                priority: str = "normal") -> bool:
    if not channels() or alert_already_sent(conn, key, within_hours) or not allowed(conn, priority):
        return False
    if send(text, text.split("\n", 1)[0], html=html or text_to_html(text), photo=photo):
        mark_alert_sent(conn, key)
        return True
    return False


def exception_watch_message(rep: dict, c: dict, d: dict, settings: dict | None = None) -> str:
    """S1.08: a setup that ISN'T approved never shows entry instructions in a notification or its preview.
    Levels stay in the hub, marked hypothetical. You can opt back in (notify.unapproved_levels); even then they come
    after a blank line, labelled hypothetical, so the lock-screen preview never shows them."""
    dg = rep.get("digits", 2)
    head = (f"KORA · WATCH ONLY · {rep['code']} {c['direction']} - {c.get('setup_name') or c.get('setup')}\n"
            f"Not approved: your experimental exception (demo / paper only). Hypothetical levels are in the hub. "
            f"Valid until {str(d.get('expires_at'))[11:16]} UTC.")
    if ((settings or {}).get("notify") or {}).get("unapproved_levels"):
        head += (f"\n\nHypothetical, not approved: entry {c['entry']:.{dg}f}, SL {c['stop']:.{dg}f}, "
                 f"TP1 {c['tp1']:.{dg}f}.")
    return head


def setup_message(report: dict, cand: dict) -> str:
    d = report["digits"]
    link = os.environ.get("DASHBOARD_PUBLIC_URL")
    lines = [
        f"KORA · {cand['grade']}-grade setup · {report['code']} {cand['direction'].upper()}",
        f"{cand['setup_name']} on {cand['timeframe']} — setup score {cand['confidence']}",
        f"Entry {cand['entry']:,.{d}f} ({cand['entry_type']})  SL {cand['stop']:,.{d}f}",
        f"TP1 {cand['tp1']:,.{d}f} ({cand['rr1']}R)  TP2 {cand['tp2']:,.{d}f} ({cand['rr2']}R)",
        f"Bias {report['bias']} · regime {report['regime']['primary']} · {report['alignment']} TFs aligned",
        "Why: " + "; ".join(cand["confluence"][:3]),
    ]
    if cand["against"]:
        lines.append("Against: " + "; ".join(cand["against"][:2]))
    lines.append(cand["calibration"]["note"])
    lines.append("Invalidation: " + cand["invalidation"])
    if link:
        lines.append(f"{link.rstrip('/')}/kora/{report['code']}")
    lines.append("Analysis only — your decision, your execution.")
    return "\n".join(lines)


# ---------------------------------------------------------------- Telegram formatting
def esc(s) -> str:
    return _html.escape(str(s), quote=False)


def setup_message_html(report: dict, cand: dict) -> str:
    """The setup alert with the numbers that matter in bold."""
    from src.analyst import style as SY
    d = report["digits"]
    f = lambda v: f"{v:,.{d}f}"   # noqa: E731
    try:
        from src.analyst.config import get_settings
        from src.store.db import kora_connection
        st = get_settings(kora_connection())
    except Exception:
        st = {}
    min_rr, appetite = st.get("min_rr", 2.0), st.get("appetite", "bold")
    side = "BUY" if cand["direction"] in ("long", "buy") else "SELL"
    dot = "🟢" if side == "BUY" else "🔴"
    lines = [
        f"{dot} <b>{esc(report['code'])} {side}</b> · <b>{esc(cand['grade'])}-grade</b> · setup score <b>{cand['confidence']}</b>",
        f"<b>{SY.style_of(cand)}</b> ({esc(cand['timeframe'])}) · {esc(cand['setup_name'])}" + (f" · rated <b>{cand['rating']}/10</b>" if cand.get("rating") is not None else ""),
        "",
        f"Entry <b>{f(cand['entry'])}</b> ({esc(cand['entry_type'])})",
        f"Stop <b>{f(cand['stop'])}</b>",
        f"TP1 <b>{f(cand['tp1'])}</b> ({cand['rr1']}R) · TP2 <b>{f(cand['tp2'])}</b> ({cand['rr2']}R)"
        + ("" if SY.best_rr(cand) >= min_rr else f" · {min_rr:g}R <b>{f(SY.rr_target(cand, min_rr))}</b>"),
    ]
    sz = cand.get("sizing") or {}
    if sz.get("lots"):
        lines.append(f"Size <b>{sz['lots']} lots</b> risks <b>${sz['risk_usd']:,.2f}</b> ({sz['risk_pct']:.1f}%)")
    lines += ["", f"<b>Kora's call:</b> {esc(SY.call(cand, min_rr, appetite))}"]
    lines += ["", f"Bias {esc(report['bias'])} · {esc(report['regime']['primary'])} · {esc(report['alignment'])} TFs aligned",
              "<b>Why:</b> " + esc("; ".join(cand["confluence"][:3]))]
    if cand.get("against"):
        lines.append("<b>Against:</b> " + esc("; ".join(cand["against"][:2])))
    lines.append("<b>Invalidation:</b> " + esc(cand["invalidation"]))
    link = os.environ.get("DASHBOARD_PUBLIC_URL")
    if link:
        lines.append(f'<a href="{esc(link.rstrip("/"))}/kora/{esc(report["code"])}">Open the full breakdown</a>')
    lines.append("<i>Analysis only — your decision, your execution.</i>")
    return "\n".join(lines)


_NUM = r"[\d,]+\.?\d*"


def text_to_html(text: str) -> str:
    """Bold the important parts of a plain Kora message (briefs, short alerts):
    the title, section headers, instruments + direction, and every price/size figure."""
    out = []
    for i, raw in enumerate(text.split("\n")):
        line = esc(raw)
        letters = re.sub(r"[^A-Za-z]", "", raw.split("(")[0])   # "PROVEN EDGES (Kora's research)" is a header too
        if i == 0 or (letters and letters.isupper() and len(letters) > 3 and not raw.strip().startswith(("•", "-"))):
            out.append(f"<b>{line}</b>")
            continue
        line = re.sub(r"^(\s*\d+\.\s+)([A-Z0-9]{2,12})", r"\1<b>\2</b>", line)              # "1. XAUUSD"
        line = re.sub(r"^(\s*)(LONG|SHORT|BUY|SELL)\b", r"\1<b>\2</b>", line)
        line = re.sub(r"\b(Entry|SL|Stop|TP1|TP2) (" + _NUM + ")", r"\1 <b>\2</b>", line)
        line = re.sub(r"\b(equity|balance) (\$" + _NUM + ")", r"\1 <b>\2</b>", line)
        line = re.sub(r"\b([A-E])-grade\b", r"<b>\1-grade</b>", line)
        line = re.sub(r"Size (" + _NUM + r" lots) · risk (\$" + _NUM + ")", r"Size <b>\1</b> · risk <b>\2</b>", line)
        line = re.sub(r"(<b>[A-E]-grade</b>) (\d+%)", r"\1 <b>\2</b>", line)
        line = re.sub(r"rated (" + _NUM + r"/10)", r"rated <b>\1</b>", line)
        line = re.sub(r"(" + _NUM + r" lots) risks (\$" + _NUM + ")", r"<b>\1</b> risks <b>\2</b>", line)
        line = re.sub(r"^(•\s*)([A-Z0-9]{2,12}):", r"\1<b>\2</b>:", line)
        line = re.sub(r"^(\s*)(Why|Against|Invalidation|Kora's call|Focus|Exit|Strength|Also watching):", r"\1<b>\2:</b>", line)
        line = re.sub(r"^(\s*)(🎯|▫️) ([A-Z0-9]{2,12} (?:BUY|SELL))", r"\1\2 <b>\3</b>", line)
        out.append(line)
    return "\n".join(out)
