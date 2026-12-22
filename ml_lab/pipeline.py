import hashlib
from pathlib import Path

import numpy as np
import pandas as pd
from django.conf import settings
from django.utils import timezone
from .ohlc import build_ohlc_dataset, run_ohlc
from intelligence.engine import load_candles
from intelligence.mtf import recent_spread

from .dataset import build_dataset, validate_candles
from .experiment import run_walk_forward
from .models import DatasetVersion, ExperimentRun
from .registry import read_dataset
from .splits import assert_no_overlap, walk_forward_splits
from .volatility import run_volatility

MIN_ROWS = 300
PIP = 0.0001  # EUR/USD style pairs only


class PipelineError(Exception):
    pass


def make_folds(ds, horizon, embargo=0):
    n = len(ds)
    train_min, test_size = n // 2, max(1, n // 10)
    pos = ds["pos"].to_numpy()
    folds = walk_forward_splits(pos, train_min, test_size, horizon, embargo)
    if not folds:
        raise PipelineError("Not enough rows for any walk-forward fold.")
    assert_no_overlap(pos, folds, horizon, embargo)
    return folds, train_min, test_size


def build_dataset_version(symbol, timeframe, horizon, k, now=None):
    df = load_candles(symbol, timeframe, 1_000_000)
    if df.empty:
        raise PipelineError("No stored candles.")
    df, vrep = validate_candles(df, timeframe)
    ds, brep = build_dataset(df, timeframe, horizon, k)
    if len(ds) < MIN_ROWS:
        raise PipelineError(f"Only {len(ds)} usable rows; need at least {MIN_ROWS}.")
    folds, _, _ = make_folds(ds, horizon)
    stamp = (now or timezone.now()).strftime("%Y%m%d_%H%M%S")
    name = f"{symbol}_{timeframe}_h{horizon}_k{k}_{stamp}"
    if DatasetVersion.objects.filter(name=name).exists():
        name = f"{name}_{DatasetVersion.objects.count()}"
    out_dir = Path(settings.DATASETS_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{name}.csv"
    ds.to_csv(path, index=False)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return DatasetVersion.objects.create(
        name=name, symbol=symbol, timeframe=timeframe, horizon=horizon, k=k, rows=len(ds),
        first_time=int(ds["open_time"].iloc[0]), last_time=int(ds["open_time"].iloc[-1]),
        class_counts=brep["class_counts"], validation=vrep, build_report=brep,
        fold_count=len(folds), content_hash=digest, file_path=str(path))


def row_costs(dv, ds):
    """Per-row cost as a fraction of price, from the recent average spread, or an
    assumed 1 pip when no ticks exist. Returns (costs, spread, source)."""
    candles = load_candles(dv.symbol, dv.timeframe, 1_000_000)
    by_time = pd.Series(candles["close"].to_numpy(), index=candles["open_time"].to_numpy())
    closes = by_time.reindex(ds["open_time"].to_numpy()).to_numpy()
    if np.isnan(closes).any():
        raise PipelineError("Some dataset rows no longer have a stored candle.")
    s = recent_spread(dv.symbol)
    if s and s > 0:
        spread, src = s, "average of recent collected ticks"
    else:
        spread, src = PIP, "ASSUMED 1.0 pip (no tick data stored yet)"
    return spread / closes, spread, src


def run_direction_experiment(dv, seed=7, embargo=0):
    ds = read_dataset(dv)
    folds, train_min, test_size = make_folds(ds, dv.horizon, embargo)
    cost, spread, src = row_costs(dv, ds)
    result = run_walk_forward(ds, folds, cost, seed=seed)
    config = {"folds": len(folds), "train_min": train_min, "test_size": test_size,
              "embargo": embargo, "spread_price": spread, "spread_source": src,
              "seed": seed, "dataset_hash": dv.content_hash}
    return ExperimentRun.objects.create(dataset=dv, config=config, results=result)


def run_volatility_experiment(dv, seed=7, embargo=0):
    ds = read_dataset(dv)
    folds, train_min, test_size = make_folds(ds, dv.horizon, embargo)
    result = run_volatility(ds, folds, seed)
    config = {"kind": "volatility", "folds": len(folds), "train_min": train_min,
              "test_size": test_size, "embargo": embargo, "seed": seed,
              "dataset_hash": dv.content_hash}
    return ExperimentRun.objects.create(dataset=dv, config=config, results=result)

def build_ohlc_dataset_version(symbol, timeframe, horizons=10, now=None):
    df = load_candles(symbol, timeframe, 1_000_000)
    if df.empty:
        raise PipelineError("No stored candles.")
    df, vrep = validate_candles(df, timeframe)
    ds, brep = build_ohlc_dataset(df, timeframe, horizons)
    if len(ds) < MIN_ROWS:
        raise PipelineError(f"Only {len(ds)} usable rows; need at least {MIN_ROWS}.")
    folds, _, _ = make_folds(ds, horizons)
    stamp = (now or timezone.now()).strftime("%Y%m%d_%H%M%S")
    name = f"{symbol}_{timeframe}_ohlc{horizons}_{stamp}"
    if DatasetVersion.objects.filter(name=name).exists():
        name = f"{name}_{DatasetVersion.objects.count()}"
    out_dir = Path(settings.DATASETS_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{name}.csv"
    ds.to_csv(path, index=False)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return DatasetVersion.objects.create(
        name=name, symbol=symbol, timeframe=timeframe, horizon=horizons, k=0.0, rows=len(ds),
        first_time=int(ds["open_time"].iloc[0]), last_time=int(ds["open_time"].iloc[-1]),
        class_counts={}, validation=vrep, build_report=brep, fold_count=len(folds),
        content_hash=digest, file_path=str(path))


def run_ohlc_experiment(dv, seed=7, embargo=0, recent_rows=0):
    ds = read_dataset(dv)
    if recent_rows:
        ds = ds.tail(recent_rows).reset_index(drop=True)
    folds, train_min, test_size = make_folds(ds, dv.horizon, embargo)
    result = run_ohlc(ds, folds, seed)
    config = {"kind": "ohlc", "folds": len(folds), "train_min": train_min,
              "test_size": test_size, "embargo": embargo, "seed": seed,
              "recent_rows": recent_rows, "dataset_hash": dv.content_hash}
    return ExperimentRun.objects.create(dataset=dv, config=config, results=result)