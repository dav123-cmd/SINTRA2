import numpy as np
import pandas as pd

from intelligence import indicators as ind


def build_labels(df, horizon, step, k=0.25, max_extra_steps=2):
    close = df["close"]
    atr = ind.atr(df).replace(0, np.nan)
    ratio = (close.shift(-horizon) - close) / atr

    label = pd.Series(
        np.where(ratio > k, 1.0, np.where(ratio < -k, -1.0, 0.0)), index=df.index)
    label[ratio.isna()] = np.nan

    fwd_max = df["high"].rolling(horizon).max().shift(-horizon)
    fwd_min = df["low"].rolling(horizon).min().shift(-horizon)

    span = df["open_time"].shift(-horizon) - df["open_time"]
    window_ok = (span / step - horizon) <= max_extra_steps  # NaN compares False

    return pd.DataFrame({
        "label_dir": label,
        "fwd_ret": np.log(close.shift(-horizon) / close),
        "fwd_range_atr": (fwd_max - fwd_min) / atr,
        "window_ok": window_ok,
    })