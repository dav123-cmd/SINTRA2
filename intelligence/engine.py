import pandas as pd
from .structure import analyse_structure
from market_data.models import Candle
from .levels import breakout, fibonacci, sr_zones, swing_points
from .patterns import detect_patterns
from . import indicators as ind
from .liquidity import analyse_liquidity
MIN_CANDLES = 60


def load_candles(symbol, timeframe, limit=500):
    rows = list(
        Candle.objects.filter(symbol=symbol, timeframe=timeframe)
        .order_by("-open_time")
        .values("open_time", "open", "high", "low", "close")[:limit]
    )
    rows.reverse()
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    for col in ("open", "high", "low", "close"):
        df[col] = df[col].astype(float)
    
    df.index = pd.to_datetime(df["open_time"], unit="s", utc=True).rename("time")
    return df


def _last(series):
    v = series.iloc[-1]
    return None if pd.isna(v) else round(float(v), 6)


def snapshot(df):
    """Latest indicator values from completed candles, plus threshold-based
    observations. These are calculations, not predictions."""
    if len(df) < MIN_CANDLES:
        return {"error": f"Need at least {MIN_CANDLES} candles, have {len(df)}.",
                "candles_used": len(df)}

    close = df["close"]
    macd = ind.macd(close)
    bb = ind.bollinger(close)
    adx = ind.adx(df)
    stoch = ind.stochastic(df)

    values = {
        "sma_20": _last(ind.sma(close, 20)),
        "sma_50": _last(ind.sma(close, 50)),
        "ema_20": _last(ind.ema(close, 20)),
        "ema_50": _last(ind.ema(close, 50)),
        "rsi_14": _last(ind.rsi(close)),
        "macd": _last(macd["macd"]),
        "macd_signal": _last(macd["signal"]),
        "macd_hist": _last(macd["hist"]),
        "bb_upper": _last(bb["upper"]),
        "bb_mid": _last(bb["mid"]),
        "bb_lower": _last(bb["lower"]),
        "atr_14": _last(ind.atr(df)),
        "adx_14": _last(adx["adx"]),
        "plus_di": _last(adx["plus_di"]),
        "minus_di": _last(adx["minus_di"]),
        "stoch_k": _last(stoch["k"]),
        "stoch_d": _last(stoch["d"]),
    }
    last_close = float(close.iloc[-1])
    v = values

    def zone(x, low, high):
        if x is None:
            return None
        return "high" if x >= high else "low" if x <= low else "neutral"

    obs = {}
    obs["rsi_zone"] = {"high": "overbought", "low": "oversold", "neutral": "neutral"}.get(
        zone(v["rsi_14"], 30, 70))
    obs["stochastic_zone"] = {"high": "overbought", "low": "oversold", "neutral": "neutral"}.get(
        zone(v["stoch_k"], 20, 80))
    if v["macd_hist"] is not None:
        obs["macd_state"] = "bullish" if v["macd_hist"] > 0 else "bearish"
    if v["ema_20"] is not None and v["ema_50"] is not None:
        if last_close > v["ema_20"] > v["ema_50"]:
            obs["ema_trend"] = "up"
        elif last_close < v["ema_20"] < v["ema_50"]:
            obs["ema_trend"] = "down"
        else:
            obs["ema_trend"] = "mixed"
    if v["bb_upper"] is not None:
        obs["bollinger_position"] = (
            "above_upper" if last_close > v["bb_upper"]
            else "below_lower" if last_close < v["bb_lower"] else "inside")
    if v["adx_14"] is not None:
        obs["trend_strength"] = "trending" if v["adx_14"] >= 25 else "weak_or_ranging"

    return {
        "candles_used": len(df),
        "last_candle_time": int(df["open_time"].iloc[-1]),
        "close": last_close,
        "indicators": values,
        "observations": obs,
        "note": "Calculated from stored completed candles. Observations use fixed "
                "thresholds and are not predictions.",
    }
def zones_for(df):
    atr_v = ind.atr(df).iloc[-1]
    if pd.isna(atr_v):
        return [], []
    swings = swing_points(df)
    last = float(df["close"].iloc[-1])
    return swings, sr_zones(swings, 0.5 * float(atr_v), last)


def full_snapshot(df):
    base = snapshot(df)
    if "error" in base:
        return base
    close = df["close"]
    last = base["close"]
    swings, zones = zones_for(df)
    below = [z for z in zones if z["price"] < last]
    above = [z for z in zones if z["price"] >= last]
    roc = (close.iloc[-1] / close.iloc[-11] - 1) * 100
    base["structure"] = {
        "momentum": {
            "roc_10": round(float(roc), 4),
            "state": "positive" if roc > 0 else "negative" if roc < 0 else "flat",
        },
        "swing_count": len(swings),
        "zones": zones,
        "nearest_support": max(below, key=lambda z: z["price"]) if below else None,
        "nearest_resistance": min(above, key=lambda z: z["price"]) if above else None,
        "fibonacci": fibonacci(swings),
        "patterns": detect_patterns(df),
        "breakout": breakout(df),
    }
    base["structure"]["market_structure"] = analyse_structure(
        df, base["indicators"]["atr_14"], base["indicators"]["adx_14"]
    )
    base["structure"]["liquidity"] = analyse_liquidity(
        df, swings, ind.atr(df)
    )
    return base