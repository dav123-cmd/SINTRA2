import hashlib
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from intelligence.engine import load_candles
from ml_lab.dataset import build_dataset, validate_candles
from ml_lab.models import DatasetVersion
from ml_lab.splits import assert_no_overlap, walk_forward_splits

MIN_ROWS = 300


class Command(BaseCommand):
    help = "Validate stored candles and build a versioned, leakage-checked dataset."

    def add_arguments(self, parser):
        parser.add_argument("--symbol", default="frxEURUSD")
        parser.add_argument("--timeframe", default="M15")
        parser.add_argument("--horizon", type=int, default=4)
        parser.add_argument("--k", type=float, default=0.25)
        parser.add_argument("--embargo", type=int, default=0)
        parser.add_argument("--train-min", type=int, default=0)
        parser.add_argument("--test-size", type=int, default=0)

    def handle(self, *args, **o):
        df = load_candles(o["symbol"], o["timeframe"], 1_000_000)
        if df.empty:
            raise CommandError("No stored candles. Run backfill_candles first.")
        df, vrep = validate_candles(df, o["timeframe"])
        ds, brep = build_dataset(df, o["timeframe"], o["horizon"], o["k"])
        if len(ds) < MIN_ROWS:
            raise CommandError(f"Only {len(ds)} usable rows; need at least {MIN_ROWS}.")

        n = len(ds)
        train_min = o["train_min"] or n // 2
        test_size = o["test_size"] or max(1, n // 10)
        pos = ds["pos"].to_numpy()
        folds = walk_forward_splits(pos, train_min, test_size, o["horizon"], o["embargo"])
        if not folds:
            raise CommandError("Not enough rows for any walk-forward fold.")
        assert_no_overlap(pos, folds, o["horizon"], o["embargo"])

        stamp = timezone.now().strftime("%Y%m%d_%H%M%S")
        name = f"{o['symbol']}_{o['timeframe']}_h{o['horizon']}_k{o['k']}_{stamp}"
        out_dir = Path(settings.DATASETS_DIR)
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{name}.csv"
        ds.to_csv(path, index=False)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()

        DatasetVersion.objects.create(
            name=name, symbol=o["symbol"], timeframe=o["timeframe"],
            horizon=o["horizon"], k=o["k"], rows=n,
            first_time=int(ds["open_time"].iloc[0]), last_time=int(ds["open_time"].iloc[-1]),
            class_counts=brep["class_counts"], validation=vrep, build_report=brep,
            fold_count=len(folds), content_hash=digest, file_path=str(path))

        w = self.stdout.write
        w(f"Dataset: {name}")
        w(f"Validation: {vrep}")
        w(f"Build: {brep}")
        w(f"Folds: {len(folds)} (train from {train_min} rows, test {test_size} rows each)")
        w("Leakage check passed: no training label reaches into any test period.")
        if n < 5000:
            w("WARNING: under 5,000 rows. Fine for checking the pipeline, far too small "
              "to judge any model.")