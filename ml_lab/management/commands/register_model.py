
from django.core.management.base import BaseCommand, CommandError

from ml_lab.models import DatasetVersion, ExperimentRun
from ml_lab.registry import (OHLC_ALGO, VOL_ALGO, RegistryError, register_ohlc_version,
                             register_version, register_volatility_version)


class Command(BaseCommand):
    help = "Fit a model on a dataset version and register it as experimental."

    def add_arguments(self, parser):
        parser.add_argument("--algorithm", required=True,
                            choices=["logistic_regression", "gradient_boosting", VOL_ALGO, OHLC_ALGO])
        parser.add_argument("--dataset", default="")
        parser.add_argument("--run", type=int, default=0)

    def handle(self, *args, **o):
        kind = {VOL_ALGO: "volatility", OHLC_ALGO: "ohlc"}.get(o["algorithm"], "direction")
        if o["dataset"]:
            dv = DatasetVersion.objects.filter(name=o["dataset"]).first()
        else:
            want_ohlc = kind == "ohlc"
            dv = next((d for d in DatasetVersion.objects.all()
                       if ((d.build_report or {}).get("kind") == "ohlc") == want_ohlc), None)
        if not dv:
            raise CommandError("No suitable dataset found.")
        if o["run"]:
            run = ExperimentRun.objects.filter(pk=o["run"]).first()
        else:
            run = next((r for r in ExperimentRun.objects.filter(dataset=dv)
                        if r.config.get("kind", "direction") == kind), None)
        if not run:
            raise CommandError(f"No {kind} experiment run for this dataset. Run the experiment first.")
        try:
            if kind == "volatility":
                mv = register_volatility_version(dv, run)
            elif kind == "ohlc":
                mv = register_ohlc_version(dv, run)
            else:
                mv = register_version(dv, run, o["algorithm"])
        except RegistryError as exc:
            raise CommandError(str(exc))
        w = self.stdout.write
        w(f"Registered id={mv.pk}: {mv} on {mv.fit_rows} rows")
        w(f"Evidence: {mv.metrics['verdict']} (best baseline: {mv.metrics['best_baseline']})")
        w("Stage is experimental. It cannot trade or be used for production forecasts.")