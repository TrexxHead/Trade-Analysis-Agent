"""Library of well-known strategies, written in the builder's rule format.

These are the methods with a public track record or a long practitioner
history. None of them is assumed to work on your instruments: the research
engine (research.py) tests each one out of sample and only promotes what
clears the bar. Open any of them in the builder to read or change the rules.
"""
from __future__ import annotations


def ind(key, out=None, shift=0, **params):
    op = {"ind": key, "params": params}
    if out:
        op["out"] = out
    if shift:
        op["shift"] = shift
    return op


def px(field="close", shift=0):
    return {"price": field, **({"shift": shift} if shift else {})}


def v(x):
    return {"value": x}


def c(a, op, b, within=1):
    d = {"a": a, "op": op, "b": b}
    if within > 1:
        d["within"] = within
    return d


PRESETS: list[dict] = [
    {
        "id": "ema_trend", "name": "EMA trend cross", "family": "Trend following",
        "evidence": "Time-series momentum (Moskowitz, Ooi & Pedersen 2012) is one of the best-documented effects in futures, gold included; strongest on longer horizons.",
        "params": {"long": [c(ind("ema", period=20), "crosses_above", ind("ema", period=50)), c(px(), ">", ind("ema", period=200))],
                   "mirror": True, "stop": {"type": "atr", "mult": 2.0}, "exit": "atr_trail", "trail_atr": 3.0},
        "variants": [{}, {"long": [c(ind("ema", period=50), "crosses_above", ind("ema", period=200))]}],
    },
    {
        "id": "donchian_breakout", "name": "Donchian breakout (Turtle)", "family": "Breakout",
        "evidence": "The Turtle channel breakout: the classic trend-following entry, long used by CTAs on metals.",
        "params": {"long": [c(px(), "crosses_above", ind("donchian", "upper", period=20))], "mirror": True,
                   "stop": {"type": "atr", "mult": 2.0}, "exit": "atr_trail", "trail_atr": 3.0},
        "variants": [{}, {"long": [c(px(), "crosses_above", ind("donchian", "upper", period=55))]}],
    },
    {
        "id": "supertrend", "name": "Supertrend flip", "family": "Trend following",
        "evidence": "ATR-band trend filter popular with practitioners; a volatility-adjusted version of trend following.",
        "params": {"long": [c(ind("supertrend", "dir", period=10, mult=3.0), "crosses_above", v(0))], "mirror": True,
                   "stop": {"type": "atr", "mult": 2.0}, "exit": "opposite"},
        "variants": [{}, {"long": [c(ind("supertrend", "dir", period=10, mult=2.0), "crosses_above", v(0))]}],
    },
    {
        "id": "rsi2", "name": "RSI(2) pullback in trend (Connors)", "family": "Mean reversion",
        "evidence": "Connors & Alvarez (2008): buy short-term oversold dips inside a long-term uptrend; well documented on equity indices, less so on metals.",
        "params": {"long": [c(px(), ">", ind("ema", period=200)), c(ind("rsi", period=2), "<", v(10))],
                   "exit_long": [c(px(), ">", ind("sma", period=5))], "mirror": True,
                   "stop": {"type": "atr", "mult": 2.5}, "exit": "cond", "max_hold": 20},
        "variants": [{}, {"long": [c(px(), ">", ind("ema", period=200)), c(ind("rsi", period=2), "<", v(5))]}],
    },
    {
        "id": "bb_reversion", "name": "Bollinger band fade", "family": "Mean reversion",
        "evidence": "Fading moves outside 2 standard deviations back to the mean; works in ranges, fails in trends - hence the ADX < 20 filter.",
        "params": {"long": [c(px(), "<", ind("bb", "lower", period=20, mult=2.0)), c(ind("adx", "adx", period=14), "<", v(20))],
                   "exit_long": [c(px(), ">", ind("bb", "mid", period=20, mult=2.0))], "mirror": True,
                   "stop": {"type": "atr", "mult": 1.5}, "exit": "cond", "max_hold": 30},
        "variants": [{}, {"long": [c(px(), "<", ind("bb", "lower", period=20, mult=2.5)), c(ind("adx", "adx", period=14), "<", v(25))]}],
    },
    {
        "id": "squeeze", "name": "Volatility squeeze breakout", "family": "Breakout",
        "evidence": "Bollinger inside Keltner = compressed volatility; expansion tends to follow (volatility clustering is well documented).",
        "params": {"long": [c(ind("bb", "upper", period=20, mult=2.0), "<", ind("keltner", "upper", period=20, atr=10, mult=1.5), within=6),
                            c(px(), "crosses_above", ind("bb", "upper", period=20, mult=2.0))], "mirror": True,
                   "stop": {"type": "atr", "mult": 1.5}, "exit": "atr_trail", "trail_atr": 2.5},
        "variants": [{}, {"exit": "fixed_2r"}],
    },
    {
        "id": "macd_trend", "name": "MACD cross with 200 EMA", "family": "Trend following",
        "evidence": "Classic momentum confirmation: MACD crosses its signal below zero, in the direction of the 200 EMA.",
        "params": {"long": [c(ind("macd", "macd", fast=12, slow=26, signal=9), "crosses_above", ind("macd", "signal", fast=12, slow=26, signal=9)),
                            c(ind("macd", "macd", fast=12, slow=26, signal=9), "<", v(0)), c(px(), ">", ind("ema", period=200))],
                   "mirror": True, "stop": {"type": "atr", "mult": 2.0}, "exit": "fixed_r", "tp_r": 2.0},
        "variants": [{}, {"exit": "atr_trail", "trail_atr": 3.0}],
    },
    {
        "id": "adx_pullback", "name": "ADX trend pullback", "family": "Trend following",
        "evidence": "Buy dips to the 20 EMA only when ADX confirms a trend: a common professional refinement of trend following.",
        "params": {"long": [c(ind("adx", "adx", period=14), ">", v(25)), c(ind("adx", "plus", period=14), ">", ind("adx", "minus", period=14)),
                            c(px("low"), "<", ind("ema", period=20)), c(px(), ">", ind("ema", period=20)), c(px(), ">", ind("ema", period=50))],
                   "mirror": True, "stop": {"type": "swing", "bars": 8}, "exit": "fixed_r", "tp_r": 2.0},
        "variants": [{}, {"exit": "ema_trail", "trail": 20}],
    },
    {
        "id": "us_open_breakout", "name": "US-session range breakout", "family": "Session",
        "evidence": "Gold's biggest hourly ranges come around the US cash open (13:30-16:00 UTC), per multi-year H1 range studies; breakouts need volatility.",
        "params": {"long": [c(px(), "crosses_above", ind("donchian", "upper", period=12))], "mirror": True, "session": [13, 17],
                   "stop": {"type": "atr", "mult": 1.5}, "exit": "fixed_r", "tp_r": 1.5, "max_hold": 24},
        "variants": [{}, {"session": [7, 11]}],
        "tf_only": ["M15"],
    },
    {
        "id": "ichimoku", "name": "Ichimoku cloud trend", "family": "Trend following",
        "evidence": "Price above the cloud with a Kijun cross: a complete trend system used widely on gold and FX.",
        "params": {"long": [c(px(), "crosses_above", ind("ichimoku", "kijun", tenkan=9, kijun=26, senkou=52)),
                            c(px(), ">", ind("ichimoku", "span_a", tenkan=9, kijun=26, senkou=52)),
                            c(px(), ">", ind("ichimoku", "span_b", tenkan=9, kijun=26, senkou=52))],
                   "mirror": True, "stop": {"type": "atr", "mult": 2.0}, "exit": "opposite"},
        "variants": [{}, {"exit": "atr_trail", "trail_atr": 3.0}],
    },
    {
        "id": "stoch_trend", "name": "Stochastic dip in trend", "family": "Mean reversion",
        "evidence": "Stochastic crossing up through 20 while above the 200 EMA: buying pullbacks in an established trend.",
        "params": {"long": [c(ind("stoch", "k", k=14, d=3, smooth=3), "crosses_above", v(20)), c(px(), ">", ind("ema", period=200))],
                   "mirror": True, "stop": {"type": "swing", "bars": 10}, "exit": "fixed_r", "tp_r": 1.5},
        "variants": [{}, {"exit": "ema_trail", "trail": 20}],
    },
]

# Market-structure strategies built from the structure engine (src/analyst/structure.py).
_smc = lambda out: ind("smc", out, swing=3)
PRESETS += [
    {
        "id": "struct_choch_fvg", "name": "CHoCH then FVG retrace", "family": "Market structure",
        "evidence": "Classic SMC entry: a change of character flips structure, then price retraces into the fair value gap the move left behind. No independent studies; tested here out of sample.",
        "params": {"long": [c(_smc("choch"), ">", v(0), within=12), c(_smc("in_bull_fvg"), ">", v(0)), c(ind("candle", "dir"), ">", v(0))],
                   "mirror": True, "stop": {"type": "swing", "bars": 8}, "exit": "fixed_r", "tp_r": 2.0},
        "variants": [{}, {"exit": "scale"}],
    },
    {
        "id": "struct_sweep_demand", "name": "Liquidity sweep into demand", "family": "Market structure",
        "evidence": "Sell-side liquidity is swept into a live demand zone and the candle closes back up. Stop orders do cluster beyond swing points (Osler 2003); whether the sweep reverses is what this tests.",
        "params": {"long": [c(_smc("ssl_sweep"), ">", v(0), within=3), c(_smc("in_demand"), ">", v(0), within=3), c(ind("candle", "dir"), ">", v(0))],
                   "mirror": True, "stop": {"type": "swing", "bars": 6}, "exit": "fixed_r", "tp_r": 2.0},
        "variants": [{}, {"long": [c(_smc("ssl_sweep"), ">", v(0), within=3), c(_smc("in_demand"), ">", v(0), within=3),
                                   c(ind("candle", "dir"), ">", v(0)), c(_smc("trend"), ">", v(0))]}],
    },
    {
        "id": "struct_ote", "name": "Discount OTE with structure", "family": "Market structure",
        "evidence": "Buy the 62-79% retracement (optimal trade entry) of an up-leg while structure is bullish; mirror for sells. Fibonacci retracement entries are widely used; evidence of an edge is anecdotal.",
        "params": {"long": [c(_smc("trend"), ">", v(0)), c(_smc("in_ote_long"), ">", v(0)), c(ind("candle", "dir"), ">", v(0))],
                   "mirror": True, "stop": {"type": "swing", "bars": 10}, "exit": "fixed_r", "tp_r": 2.0},
        "variants": [{}, {"exit": "ema_trail", "trail": 20}],
    },
]

# Structure-based models from your TikTok document (metals only). Outside evidence:
# opening-range breakouts have academic support on US equities (Zarattini & Aziz) but
# replications net of costs are mixed; sweep/FVG models have no independent studies.
PRESETS += [
    {
        "id": "smc_a", "name": "4H sweep + 15m BOS + FVG (Model A)", "family": "Liquidity sweep",
        "evidence": "@icequeenforex: 4H candle's low/high swept on 15m, break of structure, limit in the fair value gap, target the other end of the 4H candle. No independent studies of sweep/FVG models exist; stop-order clustering beyond levels is documented (Osler 2003).",
        "params": {"engine": "smc", "model": "A", "exit": "target"},
        "variants": [{}, {"exit": "fixed_2r"}, {"exit": "fixed_2r", "confirm_gold": True}],
        "tf_only": ["M15"], "instruments": ["XAUUSD", "XAGUSD"],
    },
    {
        "id": "smc_b", "name": "NY one-box opening range (Model B)", "family": "Opening range",
        "evidence": "@tradewithpat: first 15 minutes after 9:30 New York, first 5m close outside, limit on the retest. ORB is profitable on US stocks in Zarattini & Aziz (2023, working paper) but replications after costs are mixed. 8:20 is the COMEX metals open.",
        "params": {"engine": "smc", "model": "B", "exit": "target"},
        "variants": [{}, {"box_time": "08:20"}, {"box_time": "08:20", "exit": "fixed_2r"}, {"box_time": "08:20", "exit": "fixed_2r", "confirm_gold": True}],
        "tf_only": ["M5"], "instruments": ["XAUUSD", "XAGUSD"],
    },
    {
        "id": "smc_c", "name": "Daily open sweep + 1H BOS (Model C)", "family": "Liquidity sweep",
        "evidence": "@vairalstrategy: on a bearish day, price runs above the daily open, sweeps a 1H high, breaks structure; sell the retrace into the open-to-break zone, target the previous close then low (ICT 'Power of 3'). No independent studies.",
        "params": {"engine": "smc", "model": "C", "exit": "target"},
        "variants": [{}, {"bias": "ema", "entry_frac": 0.0}, {"bias": "both", "exit": "fixed_2r"}, {"bias": "ema", "entry_frac": 0.0, "confirm_gold": True}],
        "tf_only": ["H1"], "instruments": ["XAUUSD", "XAGUSD"],
    },
]

# ---- setups built for a trading style, including pure price action (no indicators beyond price itself)
PRESETS += [
    {
        "id": "ema921_pullback", "name": "9/21 EMA pullback (scalp)", "family": "Trend following", "styles": ["scalp"],
        "evidence": "The most common scalping pattern: in a short-term trend (9 EMA over 21), buy the first touch of the 9 EMA that closes back above it. Tested here; no academic study.",
        "params": {"long": [c(ind("ema", period=9), ">", ind("ema", period=21)), c(px("low"), "<", ind("ema", period=9)),
                            c(px(), ">", ind("ema", period=9)), c(px(), ">", ind("ema", period=50))],
                   "mirror": True, "stop": {"type": "swing", "bars": 5}, "exit": "fixed_r", "tp_r": 1.5, "max_hold": 24},
        "variants": [{}, {"tp_r": 2.0}],
    },
    {
        "id": "vwap_reclaim", "name": "VWAP reclaim (scalp / intraday)", "family": "Mean reversion", "styles": ["scalp", "intraday"],
        "evidence": "Institutions benchmark fills to VWAP, so price often gravitates back to it (Berkowitz, Logue & Noser 1988 on VWAP as execution benchmark). Buy the reclaim of VWAP in an uptrend.",
        "params": {"long": [c(px(), "crosses_above", ind("vwap")), c(px(), ">", ind("ema", period=200)), c(ind("rsi", period=14), "<", v(60))],
                   "mirror": True, "stop": {"type": "swing", "bars": 6}, "exit": "fixed_r", "tp_r": 1.5, "max_hold": 30},
        "variants": [{}, {"tp_r": 2.0}],
    },
    {
        "id": "london_orb", "name": "London open range breakout", "family": "Session", "styles": ["scalp", "intraday"],
        "evidence": "The London open (07:00-08:00 UTC) brings the day's first big liquidity; a break of the opening range with momentum is a long-standing FX/metals scalp. Opening-range effects documented by Crabel (1990).",
        "params": {"long": [c(px(), "crosses_above", ind("donchian", "upper", period=12))], "mirror": True, "session": [8, 11],
                   "stop": {"type": "atr", "mult": 1.2}, "exit": "fixed_r", "tp_r": 2.0, "max_hold": 24},
        "variants": [{}, {"tp_r": 1.5}],
    },
    {
        "id": "pa_sweep_reclaim", "name": "Swing-low sweep & reclaim (price action)", "family": "Price action", "styles": ["scalp", "intraday", "swing"],
        "evidence": "Pure price action: price dips below the last 20 bars' low (taking stops) and closes back above it in an uptrend. Stops cluster beyond swing points (Osler 2003); this tests whether the reclaim reverses.",
        "params": {"long": [c(px("low"), "<", ind("lowest", period=20, shift=1)), c(px(), ">", ind("lowest", period=20, shift=1)),
                            c(px(), ">", ind("ema", period=200))],
                   "mirror": True, "stop": {"type": "swing", "bars": 3}, "exit": "fixed_r", "tp_r": 2.0, "max_hold": 40},
        "variants": [{}, {"long": [c(px("low"), "<", ind("lowest", period=20, shift=1)), c(px(), ">", ind("lowest", period=20, shift=1))]}],
    },
    {
        "id": "pa_inside_bar", "name": "Inside-bar breakout (price action)", "family": "Price action", "styles": ["intraday", "swing"],
        "evidence": "Pure price action: a bar fully inside the previous one (compression), then a close above it in the trend direction. A staple of price-action traders; tested here.",
        "params": {"long": [c(px("high", 1), "<", px("high", 2)), c(px("low", 1), ">", px("low", 2)), c(px(), ">", px("high", 1)),
                            c(px(), ">", ind("ema", period=50))],
                   "mirror": True, "stop": {"type": "swing", "bars": 3}, "exit": "fixed_r", "tp_r": 2.0, "max_hold": 30},
        "variants": [{}, {"exit": "atr_trail", "trail_atr": 2.5}],
    },
    {
        "id": "pa_prev_high_break", "name": "Previous-range break (price action)", "family": "Price action", "styles": ["intraday", "swing"],
        "evidence": "Pure price action: a close above the prior session's high (24 hourly bars, or the prior 6 four-hour bars) in an uptrend. Breaks of prior-period extremes are the oldest trend entry there is.",
        "params": {"long": [c(px(), "crosses_above", ind("highest", period=24, shift=1)), c(px(), ">", ind("ema", period=100))],
                   "mirror": True, "stop": {"type": "atr", "mult": 1.5}, "exit": "fixed_r", "tp_r": 2.0, "max_hold": 48},
        "variants": [{}, {"long": [c(px(), "crosses_above", ind("highest", period=6, shift=1)), c(px(), ">", ind("ema", period=100))]}],
    },
    {
        "id": "swing_50_pullback", "name": "50 EMA pullback in a 200 trend (swing)", "family": "Trend following", "styles": ["swing"],
        "evidence": "Swing traders' classic: long-term uptrend (above the 200), buy the dip to the 50 that closes back above it, ride it with a trailing stop. Time-series momentum is strongest on these longer horizons.",
        "params": {"long": [c(px(), ">", ind("ema", period=200)), c(px("low"), "<", ind("ema", period=50)), c(px(), ">", ind("ema", period=50))],
                   "mirror": True, "stop": {"type": "swing", "bars": 6}, "exit": "atr_trail", "trail_atr": 3.0, "max_hold": 60},
        "variants": [{}, {"exit": "fixed_r", "tp_r": 3.0}],
    },
]

PRESETS += [{
    "id": "atg_ema60_macd", "name": "60 EMA + MACD zero cross (ATG)", "family": "Trend following", "styles": ["scalp", "intraday"],
    "instruments": ["V75", "V10", "V10S"],
    "evidence": "ATG Traders' V75 / V10 (1s) M5 method: price crosses the 60 EMA and the MACD bars (12/26, signal 2) cross zero the same way. A YouTube method; stop, target and timing rules are Kora's testing choices.",
    "params": {"long": [c(px(), "crosses_above", ind("ema", period=60), within=3), c(ind("macd", "macd", fast=12, slow=26, signal=2), "crosses_above", v(0), within=3),
                        c(px(), ">", ind("ema", period=60)), c(ind("macd", "macd", fast=12, slow=26, signal=2), ">", v(0))],
               "mirror": True, "stop": {"type": "swing", "bars": 6}, "exit": "fixed_r", "tp_r": 2.0, "max_hold": 36},
    "variants": [{}, {"exit": "opposite"},
                 {"max_ext": {"ref": ind("ema", period=60), "atr": 1.5}, "chop": {"ref": ind("ema", period=60), "bars": 24, "max": 4}, "cooldown": 3}],
}]

# Which trading styles each library setup suits, and the timeframes each style is tested on.
STYLE_TFS = {"scalp": ["M5"], "intraday": ["M15", "H1"], "swing": ["H4"]}
STYLE_HOLD = {"scalp": "minutes to an hour", "intraday": "a few hours", "swing": "a day to a few days"}
_DEFAULT_STYLES = {
    "ema_trend": ["intraday", "swing"], "donchian_breakout": ["intraday", "swing"], "supertrend": ["intraday", "swing"],
    "rsi2": ["scalp", "intraday", "swing"], "bb_reversion": ["scalp", "intraday"], "squeeze": ["scalp", "intraday", "swing"],
    "macd_trend": ["intraday", "swing"], "adx_pullback": ["intraday", "swing"], "us_open_breakout": ["intraday"],
    "ichimoku": ["intraday", "swing"], "stoch_trend": ["scalp", "intraday", "swing"],
    "atg_ema60_macd": ["scalp", "intraday"],
    "struct_choch_fvg": ["scalp", "intraday"], "struct_sweep_demand": ["scalp", "intraday", "swing"], "struct_ote": ["intraday", "swing"],
}
for _p in PRESETS:
    _p.setdefault("styles", _DEFAULT_STYLES.get(_p["id"]) or ["intraday"])


def style_of_tf(tf: str) -> str:
    return next((s for s, tfs in STYLE_TFS.items() if tf in tfs), "intraday")


def style_variants(presets: list[dict]) -> list[dict]:
    """One research entry per (setup, style), each tested only on that style's timeframes.
    Fixed-timeframe models (and your own strategies) keep their own timeframe and style."""
    out = []
    for p in presets:
        if p.get("mine") or p.get("tf_only"):
            tf0 = (p.get("tf_only") or [p.get("params", {}).get("entry_tf", "M15")])[0]
            out.append({**p, "style": style_of_tf(tf0), "base": p["id"]})
            continue
        for st in p.get("styles") or ["intraday"]:
            out.append({**p, "id": f"{p['id']}@{st}", "base": p["id"], "style": st, "tf_only": STYLE_TFS[st]})
    return out


PRESETS += [{
    "id": "smc_d", "name": "5 AM 4H range: close decides the day (yours)", "family": "Opening range", "styles": ["intraday"],
    "evidence": "Your XAUUSD daily strategy: mark the 05:00 New York 4H candle; the next 4H close above / below it sets buys / sells for the day; enter on 15M. Opening-range effects documented by Crabel (1990); tested here on your data.",
    "params": {"engine": "smc", "model": "D", "exit": "target"},
    "variants": [{}, {"entry_mode": "confirm"}, {"entry_mode": "close"}, {"stop_mode": "mid"}],
    "tf_only": ["M15"], "instruments": ["XAUUSD", "XAGUSD"],
}]

BY_ID = {p["id"]: p for p in PRESETS}


def preset_params(pid: str, variant: int = 0, tf: str = "M15") -> dict:
    import copy
    p = BY_ID[pid.split("@")[0]]
    out = copy.deepcopy(p["params"])
    out.update(copy.deepcopy(p["variants"][variant]) if variant < len(p["variants"]) else {})
    out["entry_tf"] = tf
    if out.get("engine") == "smc":                 # structure models have a fixed timeframe
        from src.analyst.smc import MODEL_TF
        out["entry_tf"] = MODEL_TF[out.get("model", "A")]
    return out


def as_strategy(pid: str, variant: int = 0, tf: str = "M15", instruments: list | None = None, sid: str | None = None) -> dict:
    pid = pid.split("@")[0]
    p = BY_ID[pid]
    tf = preset_params(pid, variant, tf)["entry_tf"]
    return {"id": sid or f"lib_{pid}_{variant}_{tf.lower()}", "name": f"{p['name']} · {tf}", "template": "rules",
            "instruments": instruments or [], "params": preset_params(pid, variant, tf),
            "notes": f"{p['family']}. {p['evidence']}", "source": "library", "preset": pid}
