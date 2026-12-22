from django.core.management.base import BaseCommand, CommandError

from ml_lab.pipeline import PipelineError, build_ohlc_dataset_version


class Command(BaseCommand):
    help = "Build a leakage-checked OHLC multi-horizon dataset."

    def add_arguments(self, p):
        p.add_argument("--symbol", default="frxEURUSD")
        p.add_argument("--timeframe", default="M15")
        p.add_argument("--horizons", type=int, default=10)

    def handle(self, *args, **o):
        try:
            dv = build_ohlc_dataset_version(o["symbol"], o["timeframe"], o["horizons"])
        except PipelineError as exc:
            raise CommandError(str(exc))
        self.stdout.write(f"Dataset {dv.name}: {dv.rows} rows, {dv.horizon} horizons, "
                          f"{dv.fold_count} walk-forward folds.")
        if dv.rows < 5000:
            self.stdout.write("WARNING: under 5,000 rows. Fine for checking the pipeline, "
                              "too small to judge any model.")