import os
import time
import logging
import threading
import html
import io
from collections import OrderedDict
from datetime import datetime, timezone

import requests
import yfinance as yf
import pandas as pd
from flask import Flask, request

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

# ==========================================
# CONFIGURATION
# ==========================================

TOKEN = (
    os.getenv("TELEGRAM_TOKEN")
    or os.getenv("BOT_TOKEN")
    or os.getenv("TOKEN")
    or ""
).strip()

CHAT_ID = (os.getenv("CHAT_ID") or "").strip()

RENDER_URL = (
    os.getenv("RENDER_EXTERNAL_URL")
    or "https://smc-bot-i2jt.onrender.com"
).rstrip("/")

WEBHOOK_SECRET = (
    os.getenv("TELEGRAM_WEBHOOK_SECRET") or ""
).strip()

SYMBOLS = {
    "XAUUSD": "GC=F",
    "BTCUSD": "BTC-USD",
    "EURUSD": "EURUSD=X",
    "GBPUSD": "GBPUSD=X",
    "NZDUSD": "NZDUSD=X",
    "USDJPY": "USDJPY=X",
}

TFS = ["4h", "1h", "15m"]

HIGH_IMPACT = [
    "CPI", "NFP", "NONFARM", "FOMC", "FED",
    "INTEREST RATE", "INFLATION", "GDP",
    "POWELL", "ECB", "BOE", "UNEMPLOYMENT"
]

BULLISH_WORDS = [
    "rise", "surge", "bullish", "rally",
    "gain", "strong", "hawkish", "demand"
]

BEARISH_WORDS = [
    "fall", "drop", "bearish", "crash",
    "decline", "weak", "dovish", "recession"
]

app = Flask(__name__)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
logger = logging.getLogger("SMC_BOT")
session = requests.Session()
scanner_started = False
scanner_lock = threading.Lock()
last_sent_signals = OrderedDict()
MAX_REMEMBERED_SIGNALS = 1000

@app.route("/")
def home():
    return (
        "SMC AI TRADING BOT 3.0 "
        "| MULTI-TIMEFRAME CONFIRMATION ACTIVE | "
        + datetime.now(timezone.utc).isoformat()
    )

# ==========================================
# TELEGRAM MESSAGE ENGINE
# ==========================================

def send(msg, chat_id=None):
    cid = str(chat_id or CHAT_ID)
    if not TOKEN or not cid:
        logger.warning("Telegram TOKEN or CHAT_ID missing")
        return False
    try:
        url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
        response = session.post(url, data={"chat_id": cid, "text": msg, "parse_mode": "HTML"}, timeout=20)
        response.raise_for_status()
        result = response.json()
        if not result.get("ok"):
            logger.error("Telegram rejected message: %s", result)
            return False
        return True
    except Exception as exc:
        logger.error("TELEGRAM SEND ERROR: %s", exc)
        return False

def send_photo_with_caption(photo_bytes, caption, chat_id=None):
    cid = str(chat_id or CHAT_ID)
    if not TOKEN or not cid:
        logger.warning("Telegram TOKEN or CHAT_ID missing for photo")
        return False
    try:
        url = f"https://api.telegram.org/bot{TOKEN}/sendPhoto"
        files = {"photo": ("chart.png", photo_bytes, "image/png")}
        data = {"chat_id": cid, "caption": caption, "parse_mode": "HTML"}
        r = session.post(url, data=data, files=files, timeout=30)
        r.raise_for_status()
        result = r.json()
        if not result.get("ok"):
            logger.error("Telegram rejected photo: %s", result)
            return False
        return True
    except Exception as exc:
        logger.error("TELEGRAM PHOTO ERROR: %s", exc)
        return False

# ==========================================
# HELPERS
# ==========================================

def get_decimals(sym):
    if sym in ["XAUUSD", "BTCUSD"]:
        return 2
    if sym == "USDJPY":
        return 3
    return 5

def format_price(sym, price):
    dec = get_decimals(sym)
    return f"{price:.{dec}f}"

# ==========================================
# CHART IMAGE GENERATOR - LIKE YOUR PHOTO
# ==========================================

def generate_chart_image(sym, df, sig, entry, sl, tp1, fvg_top=None, fvg_bottom=None):
    data = df.tail(80).copy()
    fig, ax = plt.subplots(figsize=(10, 6))
    fig.patch.set_facecolor("#0B0E11")
    ax.set_facecolor("#0B0E11")

    for i in range(len(data)):
        try:
            o = float(data["Open"].iloc[i]); c = float(data["Close"].iloc[i])
            h = float(data["High"].iloc[i]); l = float(data["Low"].iloc[i])
        except Exception:
            continue
        color = "#26A69A" if c >= o else "#EF5350"
        ax.plot([i, i], [l, h], color=color, linewidth=1)
        ax.add_patch(plt.Rectangle((i-0.4, min(o, c)), 0.8, abs(c-o) if abs(c-o) > 0 else 0.00001, color=color))

    # FVG zone - shaded area where entry dey
    if fvg_top is not None and fvg_bottom is not None:
        ax.axhspan(min(fvg_top, fvg_bottom), max(fvg_top, fvg_bottom), color="#2962FF", alpha=0.18, label="FVG Entry Zone")

    ax.axhline(entry, color="white", linestyle="--", linewidth=1.2, label=f"Entry (FVG) {format_price(sym, entry)}")
    ax.axhline(tp1, color="#26A69A", linestyle="-", linewidth=1.6, label=f"TP {format_price(sym, tp1)}")
    ax.axhline(sl, color="#EF5350", linestyle="-", linewidth=1.6, label=f"SL {format_price(sym, sl)}")

    txt = "SHORT" if sig == "SELL" else "LONG"
    ax.set_title(f"{sym} - {txt} | SMC AI 3.0 - 15M | Entry = FVG, SL = Sweep + Buffer", color="white", fontsize=12, fontweight="bold")
    ax.tick_params(colors="white", labelsize=8)
    for spine in ax.spines.values():
        spine.set_color("#333")
    ax.grid(color="#222", linewidth=0.5)
    ax.legend(loc="upper left", facecolor="#1E2329", edgecolor="#333", labelcolor="white", fontsize=9)

    buf = io.BytesIO()
    plt.tight_layout()
    plt.savefig(buf, format="png", dpi=150, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf

def build_signal_caption(sym, analysis, entry, sl, tp1, tp2, tp3, news_data):
    sig = analysis["signal"]
    direction_text = "SHORT" if sig == "SELL" else "LONG"
    results = analysis.get("results", {})
    entry_info = results.get("15m", {}).get("entry", {})
    display = sym
    if sym == "XAUUSD":
        display = "XAUUSD / GOLD"
    elif sym == "BTCUSD":
        display = "BTC/USD"
    elif sym in ["EURUSD", "GBPUSD", "NZDUSD", "USDJPY"]:
        display = f"{sym[:3]}/{sym[3:]}"

    caption = (
        f"{direction_text}\n\n"
        f"{display}\n\n"
        f"Entry: {format_price(sym, entry)} (FVG Zone - Wait for Retest)\n"
        f"Market Price: {format_price(sym, results.get('15m', {}).get('analysis', {}).get('price', entry))}\n\n"
        f"Leverage: 10X\n\n"
        f"TP: {format_price(sym, tp1)}\n"
        f"TP2: {format_price(sym, tp2)}\n"
        f"TP3: {format_price(sym, tp3)}\n\n"
        f"SL: {format_price(sym, sl)}\n\n"
        f"Use 5% of capital\n\n"
        f"Always use proper risk management.\n\n"
        f"---\n"
        f"SMC: 4H {results.get('4h', {}).get('analysis', {}).get('trend','?')} | "
        f"1H {results.get('1h', {}).get('analysis', {}).get('trend','?')} | "
        f"15M {results.get('15m', {}).get('analysis', {}).get('trend','?')}\n"
        f"Sweep: {entry_info.get('liquidity','?')} | BOS: {entry_info.get('bos','?')} | FVG: {entry_info.get('fvg','?')}"
    )
    return caption

def send_signal_with_chart(sym, analysis, news_data, chat_id=None):
    try:
        results = analysis.get("results", {})
        sig = analysis["signal"]
        m15 = results["15m"]["analysis"]
        entry_info = results["15m"]["entry"]
        # FIX: Use FVG entry, not market chase price
        entry = entry_info.get("fvg_entry") or m15["price"]
        fvg_top = entry_info.get("fvg_top")
        fvg_bottom = entry_info.get("fvg_bottom")
        sl, tp1, tp2, tp3, _, _ = calc_sltp(sym, sig, entry, entry_info.get("swing_low"), entry_info.get("swing_high"))
        df_15m = results["15m"]["df"]
        chart = generate_chart_image(sym, df_15m, sig, entry, sl, tp1, fvg_top, fvg_bottom)
        caption = build_signal_caption(sym, analysis, entry, sl, tp1, tp2, tp3, news_data)
        ok = send_photo_with_caption(chart, caption, chat_id)
        if not ok:
            logger.warning("Photo failed, falling back to text for %s", sym)
            return send(caption, chat_id)
        return ok
    except Exception as exc:
        logger.exception("SEND SIGNAL WITH CHART ERROR %s: %s", sym, exc)
        return False

# ==========================================
# MARKET DATA ENGINE
# ==========================================

def normalize_yfinance_columns(df):
    required = ["Open", "High", "Low", "Close", "Volume"]
    if not isinstance(df.columns, pd.MultiIndex):
        return df if all(col in df.columns for col in required) else None
    for level in range(df.columns.nlevels):
        names = list(df.columns.get_level_values(level))
        if all(col in names for col in required):
            result = df.copy()
            result.columns = names
            result = result.loc[:, ~pd.Index(result.columns).duplicated()]
            if all(col in result.columns for col in required):
                return result
    return None

def get_data(ticker, tf):
    try:
        settings = {"15m": ("15m", "5d"), "1h": ("60m", "30d"), "4h": ("60m", "60d")}
        if tf not in settings:
            logger.warning("Unsupported timeframe: %s", tf)
            return None
        interval, period = settings[tf]
        df = yf.download(ticker, interval=interval, period=period, progress=False, auto_adjust=True, threads=False)
        if df is None or df.empty:
            logger.warning("No data for %s %s", ticker, tf)
            return None
        df = normalize_yfinance_columns(df)
        if df is None:
            logger.warning("Missing or unrecognized OHLCV columns for %s", ticker)
            return None
        required = ["Open", "High", "Low", "Close", "Volume"]
        df = df[required].copy()
        df = df[~df.index.duplicated(keep="last")]
        df = df.sort_index()
        df = df.apply(pd.to_numeric, errors="coerce")
        df = df.dropna(subset=["Open", "High", "Low", "Close"])
        df["Volume"] = df["Volume"].fillna(0)
        if tf == "4h":
            df = df.resample("4h", label="right", closed="right").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}).dropna(subset=["Open", "High", "Low", "Close"])
        if len(df) < 60:
            logger.warning("Insufficient candles: %s %s (%s)", ticker, tf, len(df))
            return None
        return df
    except Exception as exc:
        logger.exception("DATA ERROR %s %s: %s", ticker, tf, exc)
        return None

# ==========================================
# SWING HIGH AND LOW DETECTION
# ==========================================

def find_swings(df, left=2, right=2):
    highs = df["High"].astype(float)
    lows = df["Low"].astype(float)
    swing_highs = []
    swing_lows = []
    for i in range(left, len(df) - right):
        high_window = highs.iloc[i-left:i+right+1]
        low_window = lows.iloc[i-left:i+right+1]
        current_high = highs.iloc[i]
        current_low = lows.iloc[i]
        if current_high == high_window.max() and (high_window == current_high).sum() == 1:
            swing_highs.append((i, float(current_high)))
        if current_low == low_window.min() and (low_window == current_low).sum() == 1:
            swing_lows.append((i, float(current_low)))
    return swing_highs, swing_lows

# ==========================================
# TIMEFRAME TREND ANALYSIS
# ==========================================

def analyze_trend(df):
    if df is None or len(df) < 60:
        raise ValueError("Insufficient candles for trend analysis")
    data = df.iloc[:-1].copy()
    if len(data) < 55:
        raise ValueError("Insufficient completed candles")
    close = data["Close"].astype(float)
    ema20 = close.ewm(span=20, adjust=False).mean().iloc[-1]
    ema50 = close.ewm(span=50, adjust=False).mean().iloc[-1]
    price = float(close.iloc[-1])
    if ema20 > ema50 and price > ema20:
        trend = "BULLISH"
    elif ema20 < ema50 and price < ema20:
        trend = "BEARISH"
    else:
        trend = "RANGING"
    swing_highs, swing_lows = find_swings(data)
    swing_high = swing_highs[-1][1] if swing_highs else None
    swing_low = swing_lows[-1][1] if swing_lows else None
    bos = "NO BOS"
    if swing_high is not None and price > swing_high:
        bos = "BULLISH BOS"
    elif swing_low is not None and price < swing_low:
        bos = "BEARISH BOS"
    return {"trend": trend, "price": price, "ema20": float(ema20), "ema50": float(ema50), "bos": bos, "swing_high": swing_high, "swing_low": swing_low, "last": data.iloc[-1], "data": data}

# ==========================================
# 15M SMC ENTRY CONFIRMATION - WITH FVG ENTRY FIX
# ==========================================

def analyze_15m_entry(df, direction):
    if df is None or len(df) < 61:
        raise ValueError("Insufficient 15M candles")
    data = df.iloc[:-1].copy()
    trend_info = analyze_trend(df)
    result = {"confirmed": False, "reason": "", "trend_info": trend_info, "liquidity": "NO SWEEP", "bos": "NO BOS", "fvg": "NO FVG", "swing_high": None, "swing_low": None, "fvg_entry": None, "fvg_top": None, "fvg_bottom": None}
    if trend_info["trend"] != direction:
        result["reason"] = "15M trend does not agree"
        return result
    swing_highs, swing_lows = find_swings(data)
    window_start = len(data) - 15
    previous_highs = [item for item in swing_highs if item[0] < window_start]
    previous_lows = [item for item in swing_lows if item[0] < window_start]
    if not previous_highs or not previous_lows:
        result["reason"] = "No suitable previous swing levels"
        return result
    reference_high = previous_highs[-1][1]
    reference_low = previous_lows[-1][1]
    result["swing_high"] = reference_high
    result["swing_low"] = reference_low
    sweep_index = None
    for i in range(window_start, len(data)):
        candle = data.iloc[i]
        candle_low = float(candle["Low"]); candle_high = float(candle["High"]); candle_close = float(candle["Close"])
        if direction == "BULLISH":
            if candle_low < reference_low and candle_close > reference_low:
                sweep_index = i
        elif direction == "BEARISH":
            if candle_high > reference_high and candle_close < reference_high:
                sweep_index = i
    if sweep_index is None:
        result["reason"] = "Waiting for liquidity sweep"
        return result
    result["liquidity"] = "SWEPT LOW" if direction == "BULLISH" else "SWEPT HIGH"
    bos_index = None
    for i in range(sweep_index + 1, len(data)):
        candle_close = float(data.iloc[i]["Close"])
        if direction == "BULLISH" and candle_close > reference_high:
            bos_index = i; break
        if direction == "BEARISH" and candle_close < reference_low:
            bos_index = i; break
    if bos_index is None:
        result["reason"] = "Liquidity sweep found; waiting for BOS"
        return result
    result["bos"] = "BULLISH BOS" if direction == "BULLISH" else "BEARISH BOS"
    latest_index = len(data) - 1
    if latest_index < bos_index + 2:
        result["reason"] = "BOS found; waiting for a post-BOS FVG"
        return result
    candle = data.iloc[-1]; third = data.iloc[-3]
    bullish_fvg = float(candle["Low"]) > float(third["High"])
    bearish_fvg = float(candle["High"]) < float(third["Low"])
    if bullish_fvg:
        result["fvg"] = "BULLISH FVG"
    elif bearish_fvg:
        result["fvg"] = "BEARISH FVG"
    fvg_confirmed = bullish_fvg if direction == "BULLISH" else bearish_fvg
    result["confirmed"] = fvg_confirmed
    if fvg_confirmed:
        result["reason"] = "Liquidity sweep, BOS and post-BOS matching FVG confirmed"
        # FIX: Calculate FVG entry zone - wait for retest, no chase
        if direction == "BULLISH":
            fvg_top = float(candle["Low"])
            fvg_bottom = float(third["High"])
        else:
            fvg_top = float(third["Low"])
            fvg_bottom = float(candle["High"])
        result["fvg_top"] = fvg_top
        result["fvg_bottom"] = fvg_bottom
        result["fvg_entry"] = (fvg_top + fvg_bottom) / 2
    else:
        result["reason"] = "Waiting for matching post-BOS FVG"
    return result

# ==========================================
# NEWS ANALYSIS ENGINE
# ==========================================

def get_news_ai(sym):
    try:
        headlines = []; news_score = 0; high_impact = False; impact_reason = ""
        ticker = yf.Ticker(SYMBOLS[sym])
        news = ticker.news or []
        for item in news[:8]:
            title = ""
            if isinstance(item, dict):
                title = item.get("title", "")
                content = item.get("content", {})
                if isinstance(content, dict):
                    title = content.get("title", title)
            if not title:
                continue
            title = str(title)
            headlines.append("• " + html.escape(title))
            upper_title = title.upper(); lower_title = title.lower()
            for keyword in HIGH_IMPACT:
                if keyword in upper_title:
                    high_impact = True
                    impact_reason = "⚠️ POSSIBLE HIGH-IMPACT NEWS HEADLINE: " + html.escape(title)
                    break
            for word in BULLISH_WORDS:
                if word in lower_title:
                    news_score += 1
            for word in BEARISH_WORDS:
                if word in lower_title:
                    news_score -= 1
        if news_score > 1:
            bias = "🟢 NEWS BULLISH"; bias_text = f"Headline keyword score is positive (+{news_score}); this is a basic text filter, not verified sentiment."
        elif news_score < -1:
            bias = "🔴 NEWS BEARISH"; bias_text = f"Headline keyword score is negative ({news_score}); this is a basic text filter, not verified sentiment."
        else:
            bias = "⚪ NEWS NEUTRAL"; bias_text = "Headline keyword score is neutral or mixed."
        return headlines, bias, bias_text, high_impact, impact_reason
    except Exception as exc:
        logger.error("NEWS ERROR: %s", exc)
        return [], "⚪ NEWS UNKNOWN", "News unavailable", False, ""

# ==========================================
# STOP LOSS AND TAKE PROFIT - FIXED VERSION
# OLD BUG: sl = entry * 1.006 (0.6% fake SL) = always hit SL
# NEW: SL = real sweep high/low + buffer, min 0.15% away, no fake cap
# ==========================================

def calc_sltp(sym, sig, entry, swing_low, swing_high):
    if entry is None or entry <= 0:
        raise ValueError("Invalid entry reference price")

    if sym == "XAUUSD":
        buffer = 4.0
    elif sym == "BTCUSD":
        buffer = 150.0
    elif sym == "USDJPY":
        buffer = 0.12
    else:
        buffer = entry * 0.0008

    if sig == "BUY":
        if swing_low is None:
            raise ValueError("Missing swing low for BUY calculation")
        sl = float(swing_low) - buffer
        min_risk = entry * 0.0015
        if entry - sl < min_risk:
            sl = entry - min_risk
        risk = entry - sl
        tp1 = entry + risk * 1.5; tp2 = entry + risk * 2.5; tp3 = entry + risk * 4.0
        reason = "Below sweep low (real structure)"
    elif sig == "SELL":
        if swing_high is None:
            raise ValueError("Missing swing high for SELL calculation")
        sl = float(swing_high) + buffer
        min_risk = entry * 0.0015
        if sl - entry < min_risk:
            sl = entry + min_risk
        risk = sl - entry
        tp1 = entry - risk * 1.5; tp2 = entry - risk * 2.5; tp3 = entry - risk * 4.0
        reason = "Above sweep high (real structure)"
    else:
        raise ValueError("Signal must be BUY or SELL")
    return sl, tp1, tp2, tp3, reason, risk

# ==========================================
# MULTI-TIMEFRAME CONFIRMATION ENGINE
# ==========================================

def analyze_mtf(sym):
    if sym not in SYMBOLS:
        return {"signal": None, "status": "INVALID SYMBOL", "reason": f"Unsupported symbol: {sym}", "results": {}}
    results = {}
    for tf in TFS:
        df = get_data(SYMBOLS[sym], tf)
        if df is None:
            return {"signal": None, "status": "DATA UNAVAILABLE", "reason": f"Could not get {tf} data", "results": results}
        try:
            results[tf] = {"df": df, "analysis": analyze_trend(df)}
        except Exception as exc:
            logger.exception("TREND ANALYSIS ERROR %s %s", sym, tf)
            return {"signal": None, "status": "ANALYSIS ERROR", "reason": f"{tf} analysis failed: {exc}", "results": results}
    h4 = results["4h"]["analysis"]; h1 = results["1h"]["analysis"]; m15_df = results["15m"]["df"]
    direction = h4["trend"]
    if direction == "RANGING":
        return {"signal": None, "status": "NO TRADE", "reason": "4H main trend is ranging", "results": results}
    if h1["trend"] != direction:
        return {"signal": None, "status": "NO TRADE", "reason": f"4H is {direction}, but 1H is {h1['trend']}", "results": results}
    try:
        entry = analyze_15m_entry(m15_df, direction)
    except Exception as exc:
        logger.exception("15M ENTRY ERROR %s", sym)
        return {"signal": None, "status": "ANALYSIS ERROR", "reason": f"15M entry analysis failed: {exc}", "results": results}
    results["15m"]["entry"] = entry
    if not entry["confirmed"]:
        return {"signal": None, "status": "NO TRADE", "reason": entry["reason"], "results": results}
    signal = "BUY" if direction == "BULLISH" else "SELL"
    return {"signal": signal, "status": "ALL TIMEFRAMES CONFIRMED", "reason": "4H + 1H + 15M confirmation passed", "results": results}

# ==========================================
# SIGNAL MESSAGE FORMATTER - text fallback
# ==========================================

def format_mtf_message(sym, analysis, news_data):
    headlines, bias, bias_text, high_impact, impact_reason = news_data
    results = analysis.get("results", {})
    msg = f"🤖 <b>SMC AI 3.0 - {html.escape(sym)}</b>\n<b>MULTI-TIMEFRAME ANALYSIS</b>\n\n"
    if "4h" in results:
        h4 = results["4h"]["analysis"]
        msg += f"<b>4H:</b> {h4['trend']}\nEMA20: {h4['ema20']:.5f}\nEMA50: {h4['ema50']:.5f}\n\n"
    if "1h" in results:
        h1 = results["1h"]["analysis"]
        msg += f"<b>1H:</b> {h1['trend']}\nEMA20: {h1['ema20']:.5f}\nEMA50: {h1['ema50']:.5f}\n\n"
    if "15m" in results:
        m15 = results["15m"]["analysis"]
        msg += f"<b>15M:</b> {m15['trend']}\nEMA20: {m15['ema20']:.5f}\nEMA50: {m15['ema50']:.5f}\n"
        entry = results["15m"].get("entry")
        if entry:
            msg += f"Liquidity: {entry.get('liquidity', 'UNKNOWN')}\nBOS: {entry.get('bos', 'UNKNOWN')}\nFVG: {entry.get('fvg', 'UNKNOWN')}\n"
    msg += f"\n<b>📰 NEWS:</b>\n{bias}\n{html.escape(str(bias_text))}\n"
    if headlines:
        msg += "\n" + "\n".join(headlines[:4]) + "\n"
    if high_impact:
        msg += f"\n{impact_reason}\n\n🚫 <b>NO TRADE</b>\nA potentially relevant headline was detected.\n"
        return msg
    if not analysis.get("signal"):
        msg += f"\n🚫 <b>NO TRADE</b>\nReason: {html.escape(str(analysis.get('reason', 'No setup')))}\n\nWaiting for all timeframes to agree."
        return msg
    sig = analysis["signal"]; m15 = results["15m"]["analysis"]; entry = results["15m"]["entry"]
    price = entry.get("fvg_entry") or m15["price"]
    swing_high = entry.get("swing_high"); swing_low = entry.get("swing_low")
    try:
        sl, tp1, tp2, tp3, sl_reason, risk = calc_sltp(sym, sig, price, swing_low, swing_high)
    except Exception as exc:
        logger.exception("SL/TP CALCULATION ERROR %s", sym)
        return msg + f"\n⚠️ <b>PRICE LEVELS NOT AVAILABLE</b>\n{html.escape(str(exc))}\n"
    dec = get_decimals(sym)
    emoji = "🟢" if sig == "BUY" else "🔴"
    msg += (
        f"\n{emoji} <b>CONFIRMED SIGNAL: {sig}</b>\n\n"
        "<b>CONFIRMATION CHECK:</b>\n✅ 4H main trend confirmed\n✅ 1H trend agrees with 4H\n✅ 15M trend agrees\n✅ 15M liquidity sweep confirmed\n✅ 15M BOS confirmed after sweep\n✅ 15M post-BOS FVG confirmed\n\n"
        f"<b>ILLUSTRATIVE PRICE LEVELS:</b>\nEntry (FVG): {price:.{dec}f}\nStop Loss: {sl:.{dec}f}\nTP1: {tp1:.{dec}f}\nTP2: {tp2:.{dec}f}\nTP3: {tp3:.{dec}f}\n\n"
        f"SL reasoning: {html.escape(sl_reason)}\nPlanned price distance: {risk:.{dec}f}\n\n"
        "⚠️ Educational analysis only. These are estimates, not guaranteed prices or returns. Test with historical data or a demo environment."
    )
    return msg

# ==========================================
# AUTOMATIC MARKET SCANNER - WITH CHART PHOTO
# ==========================================

def remember_signal(key):
    last_sent_signals[key] = True
    last_sent_signals.move_to_end(key)
    while len(last_sent_signals) > MAX_REMEMBERED_SIGNALS:
        last_sent_signals.popitem(last=False)

def auto_scanner():
    while True:
        try:
            for sym in SYMBOLS:
                try:
                    news_data = get_news_ai(sym)
                    analysis = analyze_mtf(sym)
                    if analysis.get("signal"):
                        completed_data = analysis["results"]["15m"]["analysis"]["data"]
                        candle_time = str(completed_data.index[-1])
                        key = (sym, analysis["signal"], candle_time)
                        if key not in last_sent_signals:
                            if send_signal_with_chart(sym, analysis, news_data):
                                remember_signal(key)
                            time.sleep(1)
                except Exception as exc:
                    logger.exception("SCANNER SYMBOL ERROR %s: %s", sym, exc)
            logger.info("MTF scanner cycle completed")
            time.sleep(900)
        except Exception as exc:
            logger.exception("SCANNER ERROR: %s", exc)
            time.sleep(60)

# ==========================================
# TELEGRAM WEBHOOK SETUP
# ==========================================

def set_webhook():
    if not TOKEN:
        logger.warning("Missing Telegram TOKEN")
        return
    if not RENDER_URL.startswith("https://"):
        logger.warning("RENDER_URL must be a public HTTPS URL")
        return
    time.sleep(5)
    try:
        payload = {"url": f"{RENDER_URL}/webhook"}
        if WEBHOOK_SECRET:
            payload["secret_token"] = WEBHOOK_SECRET
        response = session.post(f"https://api.telegram.org/bot{TOKEN}/setWebhook", data=payload, timeout=20)
        response.raise_for_status()
        result = response.json()
        if not result.get("ok"):
            logger.error("Webhook setup rejected: %s", result)
        else:
            logger.info("Telegram webhook configured successfully")
    except Exception as exc:
        logger.error("WEBHOOK SETUP ERROR: %s", exc)

# ==========================================
# TELEGRAM COMMAND HANDLER
# ==========================================

@app.route("/webhook", methods=["POST"])
def webhook():
    try:
        if WEBHOOK_SECRET:
            received_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if received_secret != WEBHOOK_SECRET:
                return "Unauthorized", 403
        upd = request.get_json(silent=True) or {}
        msg = upd.get("message") or {}
        text_message = (msg.get("text") or "").strip()
        cid = msg.get("chat", {}).get("id")
        if not cid:
            return "ok", 200
        command = text_message.split()
        if not command:
            return "ok", 200
        action = command[0].lower().split("@")[0]

        if action == "/start":
            send(
                "🤖 <b>SMC AI TRADING BOT 3.0</b>\n\n"
                "<b>Multi-Timeframe Confirmation:</b>\n"
                "4H = Main trend\n1H = Trend confirmation\n15M = SMC entry confirmation\n\n"
                "Available commands:\n"
                "/signal XAUUSD\n/signal BTCUSD\n/signal EURUSD\n/signal GBPUSD\n/signal NZDUSD\n/signal USDJPY\n"
                "/news XAUUSD\n\n"
                "Signals now come with chart picture + SHORT/LONG, TP, SL, Leverage.\n"
                "Entry = FVG retest, SL = Sweep + Buffer (fixed).\n"
                "Signals-only. No automatic trade execution.",
                cid
            )

        elif action == "/news":
            sym = command[1].upper() if len(command) > 1 else "XAUUSD"
            if sym not in SYMBOLS:
                send("Invalid symbol. Example: /news XAUUSD", cid)
            else:
                h, b, bt, hi, ir = get_news_ai(sym)
                message = f"📰 <b>NEWS: {html.escape(sym)}</b>\n\n{b}\n{html.escape(str(bt))}\n"
                if hi:
                    message += f"\n{ir}\n"
                if h:
                    message += "\n" + "\n".join(h[:6])
                send(message, cid)

        elif action == "/signal":
            sym = command[1].upper() if len(command) > 1 else ""
            if sym not in SYMBOLS:
                send("Invalid symbol. Example: /signal XAUUSD", cid)
            else:
                send(f"⏳ Checking {sym} on 4H, 1H and 15M...", cid)
                news_data = get_news_ai(sym)
                analysis = analyze_mtf(sym)
                if news_data[3]:
                    send(f"🚫 <b>NO TRADE - {sym}</b>\n{news_data[4]}", cid)
                elif not analysis.get("signal"):
                    send(f"🚫 <b>NO TRADE - {sym}</b>\nReason: {html.escape(str(analysis.get('reason','No setup')))}", cid)
                else:
                    send_signal_with_chart(sym, analysis, news_data, cid)

        else:
            send("Unknown command. Use /start for instructions.", cid)
        return "ok", 200
    except Exception as exc:
        logger.exception("WEBHOOK ERROR: %s", exc)
        return "ok", 200

# ==========================================
# START BACKGROUND SERVICES
# ==========================================

def start_background_services():
    global scanner_started
    with scanner_lock:
        if scanner_started:
            return
        scanner_started = True
        if TOKEN:
            threading.Thread(target=set_webhook, daemon=True, name="WebhookSetup").start()
        else:
            logger.warning("Telegram token missing; webhook setup skipped")
        if TOKEN and CHAT_ID:
            threading.Thread(target=auto_scanner, daemon=True, name="MarketScanner").start()
        else:
            logger.warning("TOKEN or CHAT_ID missing; automatic scanner not started")

if os.getenv("DISABLE_BACKGROUND_SERVICES", "0") != "1":
    start_background_services()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 10000)), use_reloader=False)