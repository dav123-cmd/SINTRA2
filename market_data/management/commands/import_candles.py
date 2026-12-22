from decimal import Decimal
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from accounts.models import AuditLog
from market_data.historical import parse_lines, verify, to_m1, derive
from market_data.models import Candle


class Command(BaseCommand):
    help = "Import historical M1 OHLC data and derive higher timeframes."

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--source", required=True)
        parser.add_argument("--tz-offset-hours", type=float, default=0)
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--with-m1", action="store_true")
        parser.add_argument("--accept-unverified", action="store_true")

    def handle(self, *args, **opts):
        path = Path(opts["path"])
        source = opts["source"].strip()
        if not source or any(not (c.isalnum() or c in "_-:") for c in source):
            raise CommandError("Source must contain only letters, digits, underscores, hyphens, or colons.")
        if not path.is_file():
            raise CommandError(f"File not found: {path}")

        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except UnicodeDecodeError as exc:
            raise CommandError(f"Could not read CSV: {exc}") from exc

        parsed = parse_lines(lines, opts["tz_offset_hours"])
        rows = parsed["rows"]
        if not rows:
            raise CommandError("No valid M1 rows found.")

        m1 = to_m1(rows)
        derived = derive(m1)
        if "H1" not in derived:
            raise CommandError("Could not derive H1 candles.")

        stored = dict(Candle.objects.filter(
            symbol="frxEURUSD", timeframe="H1"
        ).values_list("open_time", "close"))
        file_close = {c["open_time"]: c["close"] for c in derived["H1"]}
        verification = verify(
            file_close,
            stored,
            0.0,
            tz_offset_hours=opts["tz_offset_hours"],
        )

        if not verification["verified"] and not opts["accept_unverified"]:
            problems = verification["problems"]
            if not problems:
                problems = ["The import cannot be verified because no stored overlap is available."]
            raise CommandError("; ".join(problems))

        median = verification["overlap"]["median"] if verification["overlap"] else 0.0
        if not opts["apply"]:
            self.stdout.write(
                f"Dry run: {len(rows)} M1 rows; median close difference {median:.2f} pips."
            )
            return

        import_source = f"import:{source}"
        created = 0
        for timeframe, candles in derived.items():
            if timeframe == "H1":
                continue
            for candle in candles:
                _, was_created = Candle.objects.get_or_create(
                    symbol="frxEURUSD",
                    timeframe=timeframe,
                    open_time=candle["open_time"],
                    defaults={
                        "open": Decimal(str(candle["open"])),
                        "high": Decimal(str(candle["high"])),
                        "low": Decimal(str(candle["low"])),
                        "close": Decimal(str(candle["close"])),
                        "source": import_source,
                    },
                )
                created += int(was_created)

        if opts["with_m1"]:
            for epoch, open_, high, low, close in rows:
                _, was_created = Candle.objects.get_or_create(
                    symbol="frxEURUSD",
                    timeframe="M1",
                    open_time=epoch,
                    defaults={
                        "open": Decimal(str(open_)),
                        "high": Decimal(str(high)),
                        "low": Decimal(str(low)),
                        "close": Decimal(str(close)),
                        "source": import_source,
                    },
                )
                created += int(was_created)

        if not stored:
            for candle in derived["H1"]:
                _, was_created = Candle.objects.get_or_create(
                    symbol="frxEURUSD",
                    timeframe="H1",
                    open_time=candle["open_time"],
                    defaults={
                        "open": Decimal(str(candle["open"])),
                        "high": Decimal(str(candle["high"])),
                        "low": Decimal(str(candle["low"])),
                        "close": Decimal(str(candle["close"])),
                        "source": import_source,
                    },
                )
                created += int(was_created)

        AuditLog.objects.create(
            action="historical_import",
            target=f"market_data:{path.name}",
            metadata={
                "source": source,
                "rows": len(rows),
                "created": created,
                "timezone_offset_hours": opts["tz_offset_hours"],
            },
        )
        self.stdout.write(f"Applied import; created {created} candles.")
