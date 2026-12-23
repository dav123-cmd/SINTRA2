import re
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError

from accounts.models import AuditLog
from market_data.historical import (closed_share, derive, gap_report, parse_lines,
                                    to_m1, verify)
from market_data.models import Candle

SOURCE_RE = re.compile(r"^[a-z0-9_-]{1,13}$")  # "import:" + name must fit in 20 characters
BATCH = 5000


class Command(BaseCommand):
    help = "Import historical M1 candles from a file. Dry run unless --apply is given."

    def add_arguments(self, parser):
        parser.add_argument("file")
        parser.add_argument("--source", required=True)
        parser.add_argument("--symbol", default="frxEURUSD")
        parser.add_argument("--tz-offset-hours", type=float, default=0.0)
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--with-m1", action="store_true")
        parser.add_argument("--accept-unverified", action="store_true")

    def handle(self, *args, **o):
        if not SOURCE_RE.match(o["source"]):
            raise CommandError("--source must be 1-13 characters: a-z, 0-9, _ or -.")
        try:
            with open(o["file"], encoding="utf-8-sig", errors="replace") as fh:
                parsed = parse_lines(fh, o["tz_offset_hours"])
        except OSError as exc:
            raise CommandError(str(exc))
        rows, stats = parsed["rows"], parsed["stats"]
        if not rows:
            raise CommandError(f"No usable candles found. Unreadable lines: {stats['samples']}")

        symbol = o["symbol"]
        m1 = to_m1(rows)
        frames = derive(m1)
        stored = {
            t: float(c) for t, c in Candle.objects.filter(
                symbol=symbol, timeframe="H1",
                open_time__gte=rows[0][0] - 86400, open_time__lte=rows[-1][0] + 86400,
            ).exclude(source__startswith="import:").values_list("open_time", "close")}
        result = verify({c["open_time"]: c["close"] for c in frames["H1"]}, stored,
                        closed_share([r[0] for r in rows]), o["tz_offset_hours"])

        gaps = gap_report(rows)
        self.stdout.write(
            f"{len(rows)} minute rows. Bad OHLC {stats['bad_ohlc']}, duplicates "
            f"{stats['duplicates']}, unreadable {stats['unparseable']}. Gaps: {gaps}")
        if result["overlap"]:
            self.stdout.write(f"Overlap {result['overlap']['n']} hours, median close difference "
                              f"{result['overlap']['median']:.2f} pips.")
        if result["problems"]:
            raise CommandError(" ".join(result["problems"]))
        if not o["apply"]:
            self.stdout.write("Dry run: nothing written. Add --apply to import.")
            return
        if not result["verified"] and not o["accept_unverified"]:
            raise CommandError("The time zone cannot be verified: not enough stored H1 candles "
                               "overlap this file. Use --accept-unverified to import anyway.")

        if o["with_m1"]:
            frames["M1"] = m1
        source = f"import:{o['source']}"
        before = Candle.objects.filter(source=source).count()
        for tf, candles in frames.items():
            # ignore_conflicts: existing candles are never overwritten
            Candle.objects.bulk_create([
                Candle(symbol=symbol, timeframe=tf, open_time=c["open_time"], source=source,
                       **{k: Decimal(f"{c[k]:.5f}") for k in ("open", "high", "low", "close")})
                for c in candles], batch_size=BATCH, ignore_conflicts=True)
        added = Candle.objects.filter(source=source).count() - before
        AuditLog.objects.create(action="historical_import", target=symbol,
                                metadata={"source": source, "added": added,
                                          "verified": result["verified"]})
        self.stdout.write(f"Added {added} candles.")
