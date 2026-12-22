from django.core.management.base import BaseCommand, CommandError

from ml_lab.models import DatasetVersion, ExperimentRun
from ml_lab.registry import RegistryError, read_dataset
from ml_lab.splits import assert_no_overlap, walk_forward_splits
from ml_lab.volatility import run_volatility


class Command(BaseCommand):
    help = "Walk-forward volatility (range interval) experiment on a stored dataset."

    def add_arguments(self, parser):
        parser.add_argument("--dataset", default="")
        parser.add_argument("--embargo", type=int, default=0)
        parser.add_argument("--train-min", type=int, default=0)
        parser.add_argument("--test-size", type=int, default=0)
        parser.add_argument("--seed", type=int, default=7)

    def handle(self, *args, **o):
        dv = (DatasetVersion.objects.filter(name=o["dataset"]).first()
              if o["dataset"] else next((d for d in DatasetVersion.objects.all() if (d.build_report or {}).get("kind") != "ohlc"), None))
        if not dv:
            raise CommandError("No dataset found. Run build_dataset first.")
        try:
            ds = read_dataset(dv)
        except RegistryError as exc:
            raise CommandError(str(exc))
        n = len(ds)
        train_min = o["train_min"] or n // 2
        test_size = o["test_size"] or max(1, n // 10)
        pos = ds["pos"].to_numpy()
        folds = walk_forward_splits(pos, train_min, test_size, dv.horizon, o["embargo"])
        if not folds:
            raise CommandError("Not enough rows for any walk-forward fold.")
        assert_no_overlap(pos, folds, dv.horizon, o["embargo"])
        result = run_volatility(ds, folds, o["seed"])
        config = {"kind": "volatility", "folds": len(folds), "train_min": train_min,
                  "test_size": test_size, "embargo": o["embargo"], "seed": o["seed"],
                  "dataset_hash": dv.content_hash}
        ExperimentRun.objects.create(dataset=dv, config=config, results=result)

        w = self.stdout.write
        w(f"Dataset {dv.name}: {result['test_rows']} out-of-sample rows, {result['folds']} folds")
        w("Units: next-horizon range divided by ATR. Lower pinball is better. "
          "80% interval hit rate should be near 0.80.")
        w(f"{'forecaster':<24}{'pinball':>9}{'median MAE':>12}{'80% hit':>9}{'width':>8}")
        for name, r in result["models"].items():
            w(f"{name:<24}{r['mean_pinball']:>9.4f}{r['median_mae']:>12.4f}"
              f"{r['coverage_80']:>9.3f}{r['mean_width']:>8.2f}")
        s = result["models"]["model"]["skill_vs_best_baseline"]
        w(f"Skill vs best baseline ({s['baseline']}): {s['skill'] * 100:+.1f}% "
          f"pinball, wins {s['folds_won']} of {s['folds']} folds")
        w("Intervals assume independent rows. Overlapping horizons make them optimistic.")