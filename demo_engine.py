"""
demo_engine.py
--------------
Simulates Kite Connect data using yfinance + realistic options chain generation.
Used when KITE_ACCESS_TOKEN is not available (paper trading / testing mode).
All data is real market data via yfinance — just delayed ~15 mins, not live tick.
"""

import yfinance as yf
import pandas as pd
import pandas_ta as ta
import numpy as np
from datetime import datetime, date, timedelta
import math

# ── Master config — all supported underlyings ──────────────────────────────

UNDERLYING_CONFIG = {
    "NIFTY": {
        "yf_symbol": "^NSEI",
        "lot_size":  50,
        "step":      50,
        "expiry_day": 3,          # Thursday
        "fallback_price": 24500,
    },
    "BANKNIFTY": {
        "yf_symbol": "^NSEBANK",
        "lot_size":  15,
        "step":      100,
        "expiry_day": 2,          # Wednesday
        "fallback_price": 52000,
    },
    "FINNIFTY": {
        "yf_symbol": "NIFTY_FIN_SERVICE.NS",
        "yf_fallback": "^NSEBANK", # fallback if primary empty
        "lot_size":  40,
        "step":      50,
        "expiry_day": 1,          # Tuesday
        "fallback_price": 23000,
    },
    "MIDCPNIFTY": {
        "yf_symbol": "^NSEMDCP50",
        "lot_size":  75,
        "step":      25,
        "expiry_day": 0,          # Monday
        "fallback_price": 12500,
    },
    "SENSEX": {
        "yf_symbol": "^BSESN",
        "lot_size":  10,
        "step":      100,
        "expiry_day": 4,          # Friday
        "fallback_price": 72000,
    },
}

# ── Index snapshot ─────────────────────────────────────────────────────────

def get_index_snapshot(underlying: str = "NIFTY") -> dict:
    cfg = UNDERLYING_CONFIG.get(underlying, UNDERLYING_CONFIG["NIFTY"])
    sym = cfg["yf_symbol"]

    ticker = yf.Ticker(sym)
    hist   = ticker.history(period="2d", interval="1m")

    # Fallback ticker for FINNIFTY if primary returns empty
    if hist.empty and "yf_fallback" in cfg:
        ticker = yf.Ticker(cfg["yf_fallback"])
        hist   = ticker.history(period="2d", interval="1m")

    if hist.empty:
        return _fallback_snapshot(underlying)

    latest   = hist.iloc[-1]
    prev_cls = hist[hist.index.date == (date.today() - timedelta(days=1))]["Close"]
    prev_close = float(prev_cls.iloc[-1]) if not prev_cls.empty else float(hist["Close"].iloc[0])

    ltp      = float(latest["Close"])
    day_data = hist[hist.index.date == date.today()]
    day_open = float(day_data["Open"].iloc[0]) if not day_data.empty else ltp
    day_high = float(day_data["High"].max())   if not day_data.empty else ltp
    day_low  = float(day_data["Low"].min())    if not day_data.empty else ltp
    chg_pct  = round((ltp - prev_close) / prev_close * 100, 2)

    return {
        "underlying":  underlying,
        "ltp":         round(ltp, 2),
        "open":        round(day_open, 2),
        "high":        round(day_high, 2),
        "low":         round(day_low, 2),
        "prev_close":  round(prev_close, 2),
        "change_pct":  chg_pct,
        "direction":   "BULLISH" if ltp > day_open else "BEARISH",
        "lot_size":    cfg["lot_size"],
        "step":        cfg["step"],
        "data_source": "yfinance (15-min delay)",
    }


def _fallback_snapshot(underlying: str) -> dict:
    cfg = UNDERLYING_CONFIG.get(underlying, UNDERLYING_CONFIG["NIFTY"])
    ltp = cfg["fallback_price"]
    return {
        "underlying":  underlying,
        "ltp":         ltp,
        "open":        ltp - 50,
        "high":        ltp + 100,
        "low":         ltp - 150,
        "prev_close":  ltp - 30,
        "change_pct":  0.12,
        "direction":   "BULLISH",
        "lot_size":    cfg["lot_size"],
        "step":        cfg["step"],
        "data_source": "fallback (yfinance unavailable)",
    }

# ── Options chain simulation ───────────────────────────────────────────────

def get_atm_options(underlying: str, budget: int = 5000) -> list[dict]:
    """
    Generates a realistic ATM ± 4 strikes options chain using Black-Scholes pricing.
    Since yfinance doesn't have NSE options, we simulate premiums from real volatility.
    """
    cfg      = UNDERLYING_CONFIG.get(underlying, UNDERLYING_CONFIG["NIFTY"])
    snap     = get_index_snapshot(underlying)
    spot     = snap["ltp"]
    lot_size = cfg["lot_size"]
    step     = cfg["step"]
    atm      = round(spot / step) * step

    # Get real IV proxy from recent historical volatility
    sym    = cfg["yf_symbol"]
    ticker = yf.Ticker(sym)
    hist   = ticker.history(period="10d")

    # Fallback for FINNIFTY
    if hist.empty and "yf_fallback" in cfg:
        ticker = yf.Ticker(cfg["yf_fallback"])
        hist   = ticker.history(period="10d")

    if len(hist) >= 5:
        returns = hist["Close"].pct_change().dropna()
        iv = float(returns.std() * math.sqrt(252))
    else:
        iv = 0.15

    dte = days_to_expiry(underlying)
    T   = max(dte / 365, 1 / 365)
    r   = 0.065  # India risk-free rate

    strikes = [atm + i * step for i in range(-4, 5)]
    chain   = []

    for strike in strikes:
        for opt_type in ["CE", "PE"]:
            ltp = black_scholes(spot, strike, T, r, iv, opt_type)
            ltp = round(max(ltp, 0.5), 1)
            lot_cost = round(ltp * lot_size, 0)

            if lot_cost > budget * 1.2:
                continue

            moneyness = abs(strike - spot) / spot
            oi_base   = int(500000 * math.exp(-moneyness * 20))
            volume    = int(oi_base * 0.1 * (1 + np.random.uniform(-0.3, 0.3)))
            oi        = oi_base + int(np.random.uniform(-50000, 50000))

            chain.append({
                "strike":      strike,
                "type":        opt_type,
                "symbol":      f"{underlying}{get_expiry_str(underlying)}{int(strike)}{opt_type}",
                "token":       hash(f"{underlying}{strike}{opt_type}") % 1000000,
                "ltp":         ltp,
                "oi":          max(oi, 0),
                "volume":      max(volume, 0),
                "bid":         round(ltp - 0.5, 1),
                "ask":         round(ltp + 0.5, 1),
                "lot_cost":    lot_cost,
                "lot_size":    lot_size,
                "iv_pct":      round(iv * 100, 1),
                "dte":         dte,
            })

    return sorted(chain, key=lambda x: (x["strike"], x["type"]))


def black_scholes(S, K, T, r, sigma, option_type="CE") -> float:
    from scipy.stats import norm
    if T <= 0:
        return max(S - K, 0) if option_type == "CE" else max(K - S, 0)
    d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    if option_type == "CE":
        return S * norm.cdf(d1) - K * math.exp(-r * T) * norm.cdf(d2)
    else:
        return K * math.exp(-r * T) * norm.cdf(-d2) - S * norm.cdf(-d1)


def days_to_expiry(underlying: str = "NIFTY") -> int:
    """Returns days to nearest expiry day for the given underlying."""
    cfg        = UNDERLYING_CONFIG.get(underlying, UNDERLYING_CONFIG["NIFTY"])
    expiry_dow = cfg["expiry_day"]   # 0=Mon, 1=Tue, 2=Wed, 3=Thu, 4=Fri
    today      = date.today()
    days_ahead = expiry_dow - today.weekday()
    if days_ahead <= 0:
        days_ahead += 7
    return max(days_ahead, 1)


def get_expiry_str(underlying: str = "NIFTY") -> str:
    """Returns expiry date string e.g. 25JAN23"""
    cfg        = UNDERLYING_CONFIG.get(underlying, UNDERLYING_CONFIG["NIFTY"])
    expiry_dow = cfg["expiry_day"]
    today      = date.today()
    days_ahead = expiry_dow - today.weekday()
    if days_ahead <= 0:
        days_ahead += 7
    expiry = today + timedelta(days=days_ahead)
    return expiry.strftime("%y%b%d").upper()

# ── Candle data ────────────────────────────────────────────────────────────

def get_candles_with_indicators(instrument_token: int, underlying: str = "NIFTY",
                                interval: str = "1m") -> pd.DataFrame:
    """
    Fetch real 1-minute candles for the underlying index from yfinance.
    For options we use the underlying index candles (options follow index movement).
    """
    cfg = UNDERLYING_CONFIG.get(underlying, UNDERLYING_CONFIG["NIFTY"])
    sym = cfg["yf_symbol"]

    ticker = yf.Ticker(sym)
    hist   = ticker.history(period="1d", interval="1m")

    # Fallback for FINNIFTY
    if hist.empty and "yf_fallback" in cfg:
        ticker = yf.Ticker(cfg["yf_fallback"])
        hist   = ticker.history(period="1d", interval="1m")

    if hist.empty:
        return pd.DataFrame()

    df = hist[["Open", "High", "Low", "Close", "Volume"]].copy()
    df.columns = ["open", "high", "low", "close", "volume"]
    df.index.name = "date"

    # ── Indicators ────────────────────────────────────────────────────────
    df.ta.ema(length=9,  append=True)
    df.ta.ema(length=21, append=True)
    df.ta.rsi(length=14, append=True)
    df.ta.macd(append=True)
    df.ta.atr(length=14, append=True)

    # VWAP (manual — works reliably across all indices)
    df["cum_vol"]   = df["volume"].cumsum()
    df["cum_volvp"] = (df["volume"] * (df["high"] + df["low"] + df["close"]) / 3).cumsum()
    df["vwap"]      = df["cum_volvp"] / df["cum_vol"]
    df.drop(columns=["cum_vol", "cum_volvp"], inplace=True)

    # ── Candle pattern flags ───────────────────────────────────────────────
    df["body"]         = abs(df["close"] - df["open"])
    df["upper_wick"]   = df["high"] - df[["open", "close"]].max(axis=1)
    df["lower_wick"]   = df[["open", "close"]].min(axis=1) - df["low"]
    df["candle_range"] = df["high"] - df["low"]

    df["is_bullish"] = df["close"] > df["open"]
    df["is_bearish"] = df["close"] < df["open"]
    df["is_doji"]    = df["body"]  < df["candle_range"] * 0.1

    df["is_engulfing_bull"] = (
        df["is_bullish"] &
        (df["open"]  < df["close"].shift(1)) &
        (df["close"] > df["open"].shift(1))
    )
    df["is_engulfing_bear"] = (
        df["is_bearish"] &
        (df["open"]  > df["close"].shift(1)) &
        (df["close"] < df["open"].shift(1))
    )
    df["is_pinbar_bull"] = (df["lower_wick"] > df["body"] * 2) & (df["upper_wick"] < df["body"])
    df["is_pinbar_bear"] = (df["upper_wick"] > df["body"] * 2) & (df["lower_wick"] < df["body"])

    df["above_vwap"]  = df["close"] > df["vwap"]
    df["ema_bullish"] = df.get("EMA_9", df["close"]) > df.get("EMA_21", df["close"])

    return df.dropna(subset=["EMA_9", "EMA_21"])


# ── Option live price simulation ───────────────────────────────────────────

def get_option_live_price(strike: float, opt_type: str,
                           underlying: str = "NIFTY") -> dict:
    """
    Simulates live option LTP based on current index price using Black-Scholes.
    Used in Phase 2 monitoring when Kite is not connected.
    """
    cfg   = UNDERLYING_CONFIG.get(underlying, UNDERLYING_CONFIG["NIFTY"])
    snap  = get_index_snapshot(underlying)
    spot  = snap["ltp"]
    T     = max(days_to_expiry(underlying) / 365, 1 / 365)
    r     = 0.065

    sym    = cfg["yf_symbol"]
    ticker = yf.Ticker(sym)
    hist   = ticker.history(period="5d")
    if hist.empty and "yf_fallback" in cfg:
        ticker = yf.Ticker(cfg["yf_fallback"])
        hist   = ticker.history(period="5d")

    iv = float(hist["Close"].pct_change().dropna().std() * (252 ** 0.5)) if len(hist) > 2 else 0.15

    ltp = round(black_scholes(spot, strike, T, r, iv, opt_type), 1)
    return {
        "ltp":        max(ltp, 0.5),
        "spot":       spot,
        "delta":      round((spot - strike) / spot * 100, 2),
        "iv_pct":     round(iv * 100, 1),
        "dte":        days_to_expiry(underlying),
    }