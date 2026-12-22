from django.core.management.base import BaseCommand, CommandError

from ml_lab.models import DatasetVersion
from ml_lab.pipeline import PipelineError, run_ohlc_experiment
from ml_lab.registry import RegistryError


class Command(BaseCommand):
    help = "Walk-forward OHLC quantile forecast experiment. Slow: 90 models per fold."

    def add_arguments(self, p):
        p.add_argument("--dataset", default="")
        p.add_argument("--embargo", type=int, default=0)
        p.add_argument("--recent-rows", type=int, default=0,
                       help="Use only the newest N rows to keep the run short")
        p.add_argument("--seed", type=int, default=7)

    def handle(self, *args, **o):
        if o["dataset"]:
            dv = DatasetVersion.objects.filter(name=o["dataset"]).first()
        else:
            dv = next((d for d in DatasetVersion.objects.all()
                       if (d.build_report or {}).get("kind") == "ohlc"), None)
        if dv is None or (dv.build_report or {}).get("kind") != "ohlc":
            raise CommandError("No OHLC dataset found. Run build_ohlc_dataset first.")
        try:
            run = run_ohlc_experiment(dv, o["seed"], o["embargo"], o["recent_rows"])
        except (PipelineError, RegistryError) as exc:
            raise CommandError(str(exc))
        r, w = run.results, self.stdout.write
        w(f"Dataset {dv.name}: {r['test_rows']} out-of-sample rows, {r['folds']} folds, "
          f"{r['horizons']} horizons. Units: ATR. Lower pinball is better.")
        w(f"{'forecaster':<24}{'close':>9}{'high':>9}{'low':>9}{'80% hit':>9}")
        for name, m in r["models"].items():
            tp = m["target_pinball"]
            w(f"{name:<24}{tp['close']:>9.4f}{tp['high']:>9.4f}{tp['low']:>9.4f}"
              f"{m['mean_coverage_80']:>9.3f}")
        s = r["skill"]
        w(f"Skill vs best baseline ({r['best_baseline']}): overall {s['overall'] * 100:+.1f}%, "
          f"close {s['close'] * 100:+.1f}%, high {s['high'] * 100:+.1f}%, "
          f"low {s['low'] * 100:+.1f}%. Wins {r['folds_won']} of {r['folds']} folds.")
        w("Close direction accuracy by horizon (50% is chance):")
        for h, d in r["direction"].items():
            ci = f"{d['ci'][0] * 100:.1f}% to {d['ci'][1] * 100:.1f}%" if d["ci"][0] is not None else "n/a"
            w(f"  h{h}: {d['accuracy']} (95% CI {ci}, n={d['n']})")
        o1, o2 = r["open"]["1"], r["open"][str(r["horizons"])]
        w(f"Open price MAE (ATR): h1 model {o1['mae_model']} vs base close {o1['mae_persistence']}; "
          f"h{r['horizons']} model {o2['mae_model']} vs base close {o2['mae_persistence']}.")
        w("Intervals assume independent rows. Overlapping horizons make them optimistic.")