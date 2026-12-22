import numpy as np
import pandas as pd

from intelligence.scanner import STEP

from .features import FEATURE_COLUMNS, build_features
from .labels import build_labels

LOOKBACK = 50


def validate_candles(df, timeframe, max_extra_steps=2):
    """Data validation stage. Removes impossible candles and reports problems."""
    df = df.sort_values("open_time").reset_index(drop=True)
    prices = df[["open", "high", "low", "close"]]
    bad = (
        (prices <= 0).any(axis=1)
        | (df["high"] < df["low"])
        | (df["high"] < df[["open", "close"]].max(axis=1))
        | (df["low"] > df[["open", "close"]].min(axis=1))
    )
    dup = df["open_time"].duplicated()
    step = STEP[timeframe]
    gaps = int((df["open_time"].diff() > (1 + max_extra_steps) * step).sum())
    report = {
        "rows": len(df), "bad_ohlc_removed": int(bad.sum()),
        "duplicates_removed": int(dup.sum()), "large_gaps": gaps,
    }
    return df[~bad & ~dup].reset_index(drop=True), report


def build_dataset(df, timeframe, horizon, k=0.25, max_extra_steps=2):
    step = STEP[timeframe]
    feats = build_features(df)
    labs = build_labels(df, horizon, step, k, max_extra_steps)

    out = pd.concat([df[["open_time"]], feats, labs], axis=1)
    out["pos"] = np.arange(len(df))  # original candle position, used for purging

    gap = df["open_time"].diff() > (1 + max_extra_steps) * step
    lookback_bad = gap.rolling(LOOKBACK, min_periods=1).sum() > 0
    ok = out[(~lookback_bad) & out["window_ok"]]
    clean = ok.dropna(subset=FEATURE_COLUMNS + ["label_dir"])

    cols = ["pos", "open_time"] + FEATURE_COLUMNS + ["label_dir", "fwd_ret", "fwd_range_atr"]
    clean = clean[cols].reset_index(drop=True)
    counts = clean["label_dir"].value_counts().to_dict()
    report = {
        "rows_in": len(out),
        "dropped_gap_or_unlabelled": len(out) - len(ok),
        "dropped_warmup_or_nan": len(ok) - len(clean),
        "rows_out": len(clean),
        "class_counts": {str(int(c)): int(n) for c, n in counts.items()},
    }
    return clean, report