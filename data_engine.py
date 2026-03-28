import pandas as pd
import pandas_ta as ta
from kite_client import get_historical_candles, get_option_chain, get_quote
from datetime import date

def get_index_snapshot(underlying: str = "NIFTY") -> dict:
    """Current Nifty/BankNifty price + basic direction."""
    symbol_map = {
        "NIFTY":     "NSE:NIFTY 50",
        "BANKNIFTY": "NSE:NIFTY BANK",
    }
    q = get_quote([symbol_map[underlying]])
    data = list(q.values())[0]
    return {
        "underlying":    underlying,
        "ltp":           data["last_price"],
        "open":          data["ohlc"]["open"],
        "high":          data["ohlc"]["high"],
        "low":           data["ohlc"]["low"],
        "prev_close":    data["ohlc"]["close"],
        "change_pct":    round((data["last_price"] - data["ohlc"]["close"]) / data["ohlc"]["close"] * 100, 2),
        "direction":     "BULLISH" if data["last_price"] > data["ohlc"]["open"] else "BEARISH",
    }

def get_atm_options(underlying: str, budget: int = 5000) -> list[dict]:
    """
    Returns ATM ± 3 strikes filtered by:
    - premium (LTP * lot_size) within budget
    - OI > 0 (liquid strikes only)
    """
    lot_size = 50 if underlying == "NIFTY" else 15  # current lot sizes
    expiry   = get_nearest_expiry(underlying)
    chain    = get_option_chain(underlying, expiry)
    if not chain:
        return []

    # Find ATM strike
    snapshot = get_index_snapshot(underlying)
    atm = round(snapshot["ltp"] / 50) * 50 if underlying == "NIFTY" else round(snapshot["ltp"] / 100) * 100

    # Filter ATM ± 3 strikes within budget
    strikes_range = [atm + i * (50 if underlying == "NIFTY" else 100) for i in range(-3, 4)]
    filtered = [
        {**opt, "lot_cost": round(opt["ltp"] * lot_size, 2), "lot_size": lot_size}
        for opt in chain
        if opt["strike"] in strikes_range
        and opt["oi"] > 0
        and opt["ltp"] * lot_size <= budget
    ]
    return sorted(filtered, key=lambda x: (x["strike"], x["type"]))

def get_nearest_expiry(underlying: str) -> str:
    """Returns nearest weekly expiry as YYYY-MM-DD string."""
    from kite_client import kite
    instruments = kite.instruments("NFO")
    expiries = sorted(set(
        str(i["expiry"]) for i in instruments
        if i["name"] == underlying and i["instrument_type"] == "CE"
    ))
    today = str(date.today())
    future = [e for e in expiries if e >= today]
    return future[0] if future else expiries[-1]

def get_candles_with_indicators(instrument_token: int, interval: str = "minute") -> pd.DataFrame:
    """Fetch 1-min candles and compute all indicators."""
    candles = get_historical_candles(instrument_token, interval=interval, days=1)
    if not candles:
        return pd.DataFrame()

    df = pd.DataFrame(candles)
    df.set_index("date", inplace=True)
    df.columns = [c.lower() for c in df.columns]

    # Indicators
    df.ta.ema(length=9,  append=True)
    df.ta.ema(length=21, append=True)
    df.ta.vwap(append=True)
    df.ta.rsi(length=14, append=True)
    df.ta.macd(append=True)
    df.ta.atr(length=14, append=True)

    # Candle body analysis
    df["body"]        = abs(df["close"] - df["open"])
    df["upper_wick"]  = df["high"] - df[["open", "close"]].max(axis=1)
    df["lower_wick"]  = df[["open", "close"]].min(axis=1) - df["low"]
    df["is_bullish"]  = df["close"] > df["open"]
    df["is_bearish"]  = df["close"] < df["open"]
    df["is_doji"]     = df["body"] < (df["high"] - df["low"]) * 0.1
    df["is_engulfing_bull"] = (
        df["is_bullish"] &
        df["open"].shift(1).notna() &
        (df["open"] < df["close"].shift(1)) &
        (df["close"] > df["open"].shift(1))
    )
    df["is_engulfing_bear"] = (
        df["is_bearish"] &
        df["open"].shift(1).notna() &
        (df["open"] > df["close"].shift(1)) &
        (df["close"] < df["open"].shift(1))
    )
    df["is_pinbar_bull"] = (df["lower_wick"] > df["body"] * 2) & (df["upper_wick"] < df["body"])
    df["is_pinbar_bear"] = (df["upper_wick"] > df["body"] * 2) & (df["lower_wick"] < df["body"])
    df["above_vwap"]     = df["close"] > df.get("VWAP_D", df["close"])
    df["ema_bullish"]    = df.get("EMA_9", df["close"]) > df.get("EMA_21", df["close"])

    return df