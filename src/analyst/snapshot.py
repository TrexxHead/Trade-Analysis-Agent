"""Chart snapshots of Kora's setups, for alerts and briefs (PNG bytes).

Draws the recent candles of the setup's timeframe with the plan on top:
entry, stop, TP1/TP2, the risk (red) and reward (green) boxes, nearby key
levels and the live price - plus a header with the instrument, direction,
grade and confidence. Pure Pillow, no browser needed, ~50 ms per image.
"""
from __future__ import annotations

import io
from datetime import datetime, timezone

from PIL import Image, ImageDraw, ImageFont

S = 2                                   # draw at 2x, downsample -> smooth lines
W, H = 1200, 675
BG, PANEL, GRID = (11, 13, 12), (17, 20, 19), (34, 39, 37)
TXT, MUTED = (232, 236, 233), (139, 148, 143)
UP, DOWN = (155, 211, 90), (255, 98, 89)
ENTRY, TP, SL = (47, 139, 255), (72, 199, 116), (255, 69, 58)
GOLD = (233, 179, 71)
_FONTS: dict = {}


def _font(size: int, bold: bool = False):
    key = (size, bold)
    if key in _FONTS:
        return _FONTS[key]
    names = (["segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"] if bold
             else ["segoeui.ttf", "arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf"])
    f = None
    for n in names:
        try:
            f = ImageFont.truetype(n, size * S)
            break
        except OSError:
            continue
    if f is None:
        try:
            f = ImageFont.load_default(size * S)
        except TypeError:   # very old Pillow
            f = ImageFont.load_default()
    _FONTS[key] = f
    return f


def _fmt(v: float, d: int) -> str:
    return f"{v:,.{d}f}"


def _pill(dr: ImageDraw.ImageDraw, x: float, y: float, text: str, fill, fg=(255, 255, 255), size=13, bold=True, anchor="r"):
    f = _font(size, bold)
    l, t, r, b = dr.textbbox((0, 0), text, font=f)
    w, h = r - l + 16 * S, b - t + 10 * S
    x0 = x - w if anchor == "r" else x
    dr.rounded_rectangle([x0, y - h / 2, x0 + w, y + h / 2], radius=6 * S, fill=fill)
    dr.text((x0 + 8 * S, y - (b - t) / 2 - t), text, font=f, fill=fg)
    return w


def _dashed(dr, x0, x1, y, color, width=2, dash=10, gap=7):
    x = x0
    while x < x1:
        dr.line([(x, y), (min(x + dash * S, x1), y)], fill=color, width=width * S)
        x += (dash + gap) * S


def render(rep: dict, cand: dict | None, candles: list[dict], tf: str | None = None) -> bytes:
    """PNG of the setup. `cand` may be None (then just price + key levels)."""
    d = rep.get("digits", 2)
    bars = [c for c in candles if c.get("high") is not None][-70:]
    if len(bars) < 5:
        raise ValueError("not enough candles for a snapshot")
    img = Image.new("RGB", (W * S, H * S), BG)
    dr = ImageDraw.Draw(img)

    # ---- header
    code = rep.get("code", "")
    dr.text((28 * S, 20 * S), code, font=_font(30, True), fill=TXT)
    cw = dr.textlength(code, font=_font(30, True))
    x = 28 * S + cw + 14 * S
    if cand:
        long_ = cand["direction"] in ("long", "buy")
        x += _pill(dr, x, 40 * S, ("BUY" if long_ else "SELL"), UP if long_ else DOWN, (10, 12, 11), 17, anchor="l") + 10 * S
        x += _pill(dr, x, 40 * S, f"{cand['grade']}-grade · score {cand['confidence']}", (40, 46, 44), TXT, 15, anchor="l") + 10 * S
        if cand.get("rating") is not None:
            _pill(dr, x, 40 * S, f"rated {cand['rating']}/10", (40, 46, 44), GOLD, 15, anchor="l")
        sub = f"{cand['setup_name']} · {tf or cand.get('timeframe', '')}"
    else:
        sub = f"{rep.get('bias', '')} bias · {tf or rep.get('exec_tf', '')}"
    dr.text((28 * S, 62 * S), sub, font=_font(16), fill=MUTED)
    price = rep.get("price") or bars[-1]["close"]
    pt = _fmt(price, d)
    dr.text((W * S - 28 * S, 22 * S), pt, font=_font(28, True), fill=TXT, anchor="ra")
    chg = rep.get("day_change_pct")
    if chg is not None:
        dr.text((W * S - 28 * S, 62 * S), f"{chg:+.2f}% today", font=_font(15), fill=UP if chg >= 0 else DOWN, anchor="ra")

    # ---- chart geometry
    L, T, R, B = 20 * S, 100 * S, (W - 150) * S, (H - 50) * S
    dr.rounded_rectangle([L - 8 * S, T - 10 * S, W * S - 20 * S, B + 10 * S], radius=14 * S, fill=PANEL)
    plan_w = 170 * S if cand else 0                       # room to the right of the last candle for the trade box
    cx1 = R - plan_w
    lo = min(c["low"] for c in bars)
    hi = max(c["high"] for c in bars)
    if cand:
        lvls = [cand["entry"], cand["stop"], cand["tp1"], cand["tp2"]]
        lo, hi = min(lo, *lvls), max(hi, *lvls)
    pad = (hi - lo) * 0.08 or 1
    lo, hi = lo - pad, hi + pad
    Y = lambda p: B - (p - lo) / (hi - lo) * (B - T)      # noqa: E731
    n = len(bars)
    step = (cx1 - L) / n
    bw = max(2 * S, step * 0.62)

    # grid + price axis
    for i in range(6):
        p = lo + (hi - lo) * i / 5
        y = Y(p)
        dr.line([(L, y), (R, y)], fill=GRID, width=1 * S)
        dr.text((R + 10 * S, y), _fmt(p, d), font=_font(12), fill=MUTED, anchor="lm")

    # key levels (nearest few inside the view)
    for k in sorted(rep.get("key_levels") or [], key=lambda k: abs(k.get("distance_atr") or 9))[:5]:
        p = k.get("price")
        if p is None or not (lo < p < hi):
            continue
        y = Y(p)
        _dashed(dr, L, R, y, (88, 96, 92), 1, 4, 5)
        tag = f"{k.get('tf', '')} {'R' if k.get('kind') == 'resistance' else 'S'}".strip()
        dr.text((L + 6 * S, y - 3 * S), tag, font=_font(11), fill=MUTED, anchor="ls")

    # candles
    for i, c in enumerate(bars):
        x = L + step * (i + 0.5)
        up = c["close"] >= c["open"]
        col = UP if up else DOWN
        dr.line([(x, Y(c["high"])), (x, Y(c["low"]))], fill=col, width=max(1, int(1.2 * S)))
        y0, y1 = sorted((Y(c["open"]), Y(c["close"])))
        dr.rectangle([x - bw / 2, y0, x + bw / 2, max(y1, y0 + 1 * S)], fill=col)

    # the plan
    if cand:
        bx0, bx1 = cx1 + 8 * S, R - 6 * S
        ye, ys, y1, y2 = Y(cand["entry"]), Y(cand["stop"]), Y(cand["tp1"]), Y(cand["tp2"])
        ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
        od = ImageDraw.Draw(ov)
        od.rectangle([bx0, min(ye, ys), bx1, max(ye, ys)], fill=(*SL, 60))
        od.rectangle([bx0, min(ye, y2), bx1, max(ye, y2)], fill=(*TP, 38))
        od.rectangle([bx0, min(ye, y1), bx1, max(ye, y1)], fill=(*TP, 42))
        img.paste(Image.alpha_composite(img.convert("RGBA"), ov).convert("RGB"))
        dr = ImageDraw.Draw(img)
        for y, col, w in ((y2, TP, 2), (y1, TP, 2), (ys, SL, 2), (ye, ENTRY, 3)):
            _dashed(dr, L, R, y, col, w)
        lab = [(ye, f"ENTRY {_fmt(cand['entry'], d)}", ENTRY), (ys, f"SL {_fmt(cand['stop'], d)}", SL),
               (y1, f"TP1 {_fmt(cand['tp1'], d)} · {cand['rr1']}R", TP), (y2, f"TP2 {_fmt(cand['tp2'], d)} · {cand['rr2']}R", TP)]
        # keep labels from overlapping
        lab.sort(key=lambda t: t[0])
        gap, last = 26 * S, -1e9
        placed = []
        for y, t, col in lab:
            y = max(y, last + gap)
            placed.append((y, t, col))
            last = y
        if placed and placed[-1][0] > B:
            shift = placed[-1][0] - B
            placed = [(y - shift, t, col) for y, t, col in placed]
        for y, t, col in placed:
            _pill(dr, bx1, y, t, col, (255, 255, 255) if col != TP else (8, 30, 16), 13)

    # live price
    yp = Y(price)
    if T <= yp <= B:
        _pill(dr, W * S - 24 * S, yp, _fmt(price, d), GOLD, (20, 14, 2), 12)

    # ---- footer
    when = datetime.now(timezone.utc).strftime("%d %b %H:%M UTC")
    foot = f"Kora · {when}"
    if cand and (cand.get("sizing") or {}).get("lots"):
        sz = cand["sizing"]
        foot += f"  ·  {sz['lots']} lots risks ${sz['risk_usd']:,.2f} ({sz['risk_pct']:.1f}%)"
    dr.text((28 * S, (H - 22) * S), foot, font=_font(13), fill=MUTED, anchor="lm")
    dr.text((W * S - 28 * S, (H - 22) * S), "Analysis only - your decision, your execution", font=_font(13), fill=MUTED, anchor="rm")

    out = img.resize((W, H), Image.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def for_candidate(rep: dict, cand: dict | None, candles_by_tf: dict | None = None) -> bytes | None:
    """Snapshot using candles we already have, else fetch them. None if it can't be drawn."""
    tf = (cand or {}).get("timeframe") or rep.get("exec_tf") or "H1"
    candles = (candles_by_tf or {}).get(tf)
    try:
        if not candles:
            from src.analyst.config import by_code
            from src.live.sources import fetch_candles_sync
            meta = by_code().get(rep["code"])
            if not meta:
                return None
            from src.store.db import kora_connection, kv_get
            src = (kv_get(kora_connection(), "heartbeat") or {}).get("source")
            candles = fetch_candles_sync(meta, tf, 120, src)
        last, atr = candles[-1]["close"], rep.get("atr") or 0
        if rep.get("price") and atr and abs(last - rep["price"]) > 6 * atr:
            raise ValueError("candles don't match the analysed price - skipping a misleading picture")
        return render(rep, cand, candles, tf)
    except Exception as e:
        import sys
        print(f"snapshot failed for {rep.get('code')}: {e}", file=sys.stderr)
        return None


def mt5_chart(rep: dict, cand: dict | None) -> bytes | None:
    """Your real MT5 chart with Kora's plan drawn on it (needs MT5 + the KoraSnap EA), else None."""
    try:
        from src.ingest import mt5_local
        if not mt5_local.available():
            return None
        from src.analyst.config import by_code
        from src.ingest import mt5_snap
        meta = by_code().get(rep["code"]) or {}
        tf = (cand or {}).get("timeframe") or rep.get("exec_tf") or "H1"
        title = ""
        if cand:
            side = "BUY" if cand["direction"] in ("long", "buy") else "SELL"
            title = f"Kora: {side} {cand['setup_name']} - {cand['grade']}-grade · score {cand['confidence']}"
        return mt5_snap.capture(meta.get("symbol") or rep["code"], tf, cand, rep.get("digits", 2), title)
    except Exception as e:
        import sys
        print(f"MT5 snapshot failed for {rep.get('code')}: {e}", file=sys.stderr)
        return None


def photos_for(rep: dict, cand: dict | None, candles_by_tf: dict | None = None, settings: dict | None = None) -> list[bytes]:
    """The pictures for an alert: [your MT5 chart (if available), Kora's chart]."""
    n = (settings or {}).get("notify") or {}
    out = []
    if n.get("mt5_snapshots", True):
        m = mt5_chart(rep, cand)
        if m:
            out.append(m)
    k = for_candidate(rep, cand, candles_by_tf)
    if k:
        out.append(k)
    return out
