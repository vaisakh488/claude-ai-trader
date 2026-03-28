"""
signal_engine.py
----------------
Trend detection and exit signal logic.
Works with both live Kite data and demo yfinance data.
"""

import pandas as pd


def get_trend_signal(df: pd.DataFrame) -> dict:
    """Analyse last 5 candles and return trend summary."""
    if df.empty or len(df) < 5:
        return {"trend": "UNKNOWN", "confidence": 0, "score": 0}

    last  = df.iloc[-1]
    prev5 = df.iloc[-5:]

    bullish_candles = int(prev5["is_bullish"].sum())
    bearish_candles = int(prev5["is_bearish"].sum())
    above_vwap      = bool(last.get("above_vwap", False))
    ema_bullish     = bool(last.get("ema_bullish", False))
    rsi             = float(last.get("RSI_14", 50))
    macd            = float(last.get("MACD_12_26_9", 0))
    macd_signal     = float(last.get("MACDs_12_26_9", 0))

    score = 0
    score += 2 if bullish_candles >= 3 else (-2 if bearish_candles >= 3 else 0)
    score += 1 if above_vwap   else -1
    score += 1 if ema_bullish  else -1
    score += 1 if rsi > 55     else (-1 if rsi < 45 else 0)
    score += 1 if macd > macd_signal else -1

    trend = (
        "STRONG_BULL" if score >= 4  else
        "BULL"        if score >= 2  else
        "STRONG_BEAR" if score <= -4 else
        "BEAR"        if score <= -2 else
        "SIDEWAYS"
    )

    return {
        "trend":           trend,
        "score":           score,
        "confidence":      min(abs(score) * 16, 100),
        "above_vwap":      above_vwap,
        "ema_bullish":     ema_bullish,
        "rsi":             round(rsi, 1),
        "macd_bullish":    macd > macd_signal,
        "bullish_candles": bullish_candles,
        "bearish_candles": bearish_candles,
        "last_close":      round(float(last["close"]), 2),
        "vwap":            round(float(last.get("vwap", last["close"])), 2),
        "ema9":            round(float(last.get("EMA_9",  last["close"])), 2),
        "ema21":           round(float(last.get("EMA_21", last["close"])), 2),
    }


def get_exit_signal(df: pd.DataFrame, entry_price: float,
                    target_pct: float = 30, sl_pct: float = 20) -> dict:
    """
    Evaluate whether to exit the active trade.
    Returns action: HOLD | EXIT_SL | EXIT_TARGET | EXIT_PATTERN | EXIT_PARTIAL
    """
    if df.empty:
        return {"action": "HOLD", "reason": "Waiting for data", "ltp": entry_price, "pnl_pct": 0}

    last = df.iloc[-1]
    ltp  = float(last["close"])
    pnl  = round((ltp - entry_price) / entry_price * 100, 2)

    # Hard SL / Target
    if pnl <= -sl_pct:
        return {"action": "EXIT_SL",
                "reason": f"Stop loss hit — {pnl}% loss. Exit immediately.",
                "ltp": ltp, "pnl_pct": pnl, "urgency": "HIGH"}

    if pnl >= target_pct:
        return {"action": "EXIT_TARGET",
                "reason": f"Target reached — {pnl}% profit. Book now.",
                "ltp": ltp, "pnl_pct": pnl, "urgency": "HIGH"}

    # Pattern-based exits
    if bool(last.get("is_engulfing_bear", False)):
        return {"action": "EXIT_PATTERN",
                "reason": f"Bearish engulfing candle — reversal signal. P&L: {pnl}%",
                "ltp": ltp, "pnl_pct": pnl, "urgency": "MEDIUM"}

    if bool(last.get("is_pinbar_bear", False)) and pnl > 10:
        return {"action": "EXIT_PATTERN",
                "reason": f"Bearish pinbar at profit — protect gains. P&L: {pnl}%",
                "ltp": ltp, "pnl_pct": pnl, "urgency": "MEDIUM"}

    if bool(last.get("is_doji", False)) and pnl > 15:
        return {"action": "EXIT_PARTIAL",
                "reason": f"Doji at good profit — consider partial exit. P&L: {pnl}%",
                "ltp": ltp, "pnl_pct": pnl, "urgency": "LOW"}

    if not bool(last.get("above_vwap", True)) and pnl > 5:
        return {"action": "EXIT_PATTERN",
                "reason": f"Price crossed below VWAP — momentum fading. P&L: {pnl}%",
                "ltp": ltp, "pnl_pct": pnl, "urgency": "MEDIUM"}

    # Time-based exit warning
    now_hour = pd.Timestamp.now().hour
    now_min  = pd.Timestamp.now().minute
    if now_hour == 14 and now_min >= 30:
        return {"action": "EXIT_TIME",
                "reason": f"2:30 PM — mandatory exit before market close. P&L: {pnl}%",
                "ltp": ltp, "pnl_pct": pnl, "urgency": "HIGH"}

    return {"action": "HOLD",
            "reason": f"Trade healthy. P&L: {pnl}%. No exit signal.",
            "ltp": ltp, "pnl_pct": pnl, "urgency": "NONE"}