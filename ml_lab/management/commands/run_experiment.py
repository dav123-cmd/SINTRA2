import hashlib
import io
from pathlib import Path

import numpy as np
import pandas as pd
from django.core.management.base import BaseCommand, CommandError

from intelligence.engine import load_candles
from intelligence.mtf import recent_spread
from ml_lab.experiment import run_walk_forward
from ml_lab.models import DatasetVersion, ExperimentRun
from ml_lab.splits import assert_no_overlap, walk_forward_splits

PIP = 0.0001  # EUR/USD style pairs only


class Command(BaseCommand):
    help = "Walk-forward baseline experiment on a stored dataset version."

    def add_arguments(self, parser):
        parser.add_argument("--dataset", default="", help="Dataset name; default is the latest")
        parser.add_argument("--embargo", type=int, default=0)
        parser.add_argument("--train-min", type=int, default=0)
        parser.add_argument("--test-size", type=int, default=0)
        parser.add_argument("--spread-pips", type=float, default=0.0)
        parser.add_argument("--seed", type=int, default=7)

    def handle(self, *args, **o):
        dv = (DatasetVersion.objects.filter(name=o["dataset"]).first()
              if o["dataset"] else next((d for d in DatasetVersion.objects.all() if (d.build_report or {}).get("kind") != "ohlc"), None))
        if not dv:
            raise CommandError("No dataset found. Run build_dataset first.")
        try:
            raw = Path(dv.file_path).read_bytes()
        except OSError as exc:
            raise CommandError(f"Cannot read dataset file: {exc}")
        if hashlib.sha256(raw).hexdigest() != dv.content_hash:
            raise CommandError("Dataset file changed since it was built (hash mismatch).")
        ds = pd.read_csv(io.BytesIO(raw))

        n = len(ds)
        train_min = o["train_min"] or n // 2
        test_size = o["test_size"] or max(1, n // 10)
        pos = ds["pos"].to_numpy()
        folds = walk_forward_splits(pos, train_min, test_size, dv.horizon, o["embargo"])
        if not folds:
            raise CommandError("Not enough rows for any walk-forward fold.")
        assert_no_overlap(pos, folds, dv.horizon, o["embargo"])

        candles = load_candles(dv.symbol, dv.timeframe, 1_000_000)
        close_by_time = pd.Series(candles["close"].to_numpy(),
                                  index=candles["open_time"].to_numpy())
        closes = close_by_time.reindex(ds["open_time"].to_numpy()).to_numpy()
        if np.isnan(closes).any():
            raise CommandError("Some dataset rows no longer have a stored candle.")

        if o["spread_pips"] > 0:
            spread, src = o["spread_pips"] * PIP, "user-specified"
        else:
            s = recent_spread(dv.symbol)
            if s and s > 0:
                spread, src = s, "average of recent collected ticks"
            else:
                spread, src = PIP, "ASSUMED 1.0 pip (no tick data stored yet)"

        result = run_walk_forward(ds, folds, spread / closes, seed=o["seed"])
        config = {"folds": len(folds), "train_min": train_min, "test_size": test_size,
                  "embargo": o["embargo"], "spread_price": spread, "spread_source": src,
                  "seed": o["seed"], "dataset_hash": dv.content_hash}
        ExperimentRun.objects.create(dataset=dv, config=config, results=result)
        self.report(dv, config, result)

    def report(self, dv, config, result):
        w = self.stdout.write
        w(f"Dataset {dv.name}: {result['test_rows']} out-of-sample rows, {result['folds']} folds")
        w(f"Spread: {config['spread_price'] / PIP:.2f} pips ({config['spread_source']})")
        w("")
        w(f"{'model':<22}{'acc':>7}{'95% CI':>16}{'macroF1':>9}{'trades':>8}"
          f"{'net bp/trade':>14}{'gross bp':>10}")
        for name, r in result["models"].items():
            t1 = r["trading"]["1x_spread"]
            t0 = r["trading"]["0x_spread"]
            ci = f"[{r['accuracy_ci'][0]:.3f},{r['accuracy_ci'][1]:.3f}]"
            net = t1.get("expectancy_bp", "-")
            gross = t0.get("expectancy_bp", "-")
            w(f"{name:<22}{r['accuracy']:>7.3f}{ci:>16}{r['macro_f1']:>9.3f}"
              f"{t1['trades']:>8}{net!s:>14}{gross!s:>10}")
        w("")
        for name in ("logistic_regression", "gradient_boosting"):
            v = result["models"][name]["verdict_vs_best_baseline"]
            w(f"{name}: {v['result']} (best baseline: {v['baseline']})")
        w("Intervals assume independent rows. Overlapping horizons make them too "
          "optimistic, so treat any narrow win with suspicion.")