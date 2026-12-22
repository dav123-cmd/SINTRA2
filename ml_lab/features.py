import numpy as np
import pandas as pd

from intelligence import indicators as ind

FEATURE_COLUMNS = [
    "ret_1", "ret_3", "ret_5", "ret_10", "ret_20", "vol_20",
    "rsi_14", "macd_hist_atr", "ema_spread_atr", "close_ema20_atr",
    "bb_pctb", "bb_width_pct", "atr_pct", "adx_14", "di_diff",
    "stoch_k", "stoch_d", "body_atr", "upper_wick_atr", "lower_wick_atr",
    "range_atr", "hour_sin", "hour_cos", "dow_sin", "dow_cos",
]


def build_features(df):
    close, open_ = df["close"], df["open"]
    high, low = df["high"], df["low"]
    atr = ind.atr(df)
    a = atr.replace(0, np.nan)
    logc = np.log(close)

    f = pd.DataFrame(index=df.index)
    for n in (1, 3, 5, 10, 20):
        f[f"ret_{n}"] = logc.diff(n)
    f["vol_20"] = logc.diff().rolling(20, min_periods=20).std(ddof=0)
    f["rsi_14"] = ind.rsi(close)
    f["macd_hist_atr"] = ind.macd(close)["hist"] / a
    ema20, ema50 = ind.ema(close, 20), ind.ema(close, 50)
    f["ema_spread_atr"] = (ema20 - ema50) / a
    f["close_ema20_atr"] = (close - ema20) / a
    bb = ind.bollinger(close)
    width = (bb["upper"] - bb["lower"]).replace(0, np.nan)
    f["bb_pctb"] = (close - bb["lower"]) / width
    f["bb_width_pct"] = width / bb["mid"]
    f["atr_pct"] = atr / close
    adx = ind.adx(df)
    f["adx_14"] = adx["adx"]
    f["di_diff"] = adx["plus_di"] - adx["minus_di"]
    st = ind.stochastic(df)
    f["stoch_k"], f["stoch_d"] = st["k"], st["d"]
    f["body_atr"] = (close - open_) / a
    f["upper_wick_atr"] = (high - np.maximum(open_, close)) / a
    f["lower_wick_atr"] = (np.minimum(open_, close) - low) / a
    f["range_atr"] = (high - low) / a

    t = pd.to_datetime(df["open_time"], unit="s", utc=True)
    hour = t.dt.hour + t.dt.minute / 60
    f["hour_sin"] = np.sin(2 * np.pi * hour / 24)
    f["hour_cos"] = np.cos(2 * np.pi * hour / 24)
    f["dow_sin"] = np.sin(2 * np.pi * t.dt.dayofweek / 7)
    f["dow_cos"] = np.cos(2 * np.pi * t.dt.dayofweek / 7)
    return f[FEATURE_COLUMNS].replace([np.inf, -np.inf], np.nan)