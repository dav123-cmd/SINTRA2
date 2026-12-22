from datetime import datetime, timezone as dt_tz

from django.core.management.base import BaseCommand
from django.db.models import Avg, Max, Min, Count, F

from market_data.models import Candle, ConnectionEvent, Tick

SECONDS = {
    "M1": 60, "M5": 300, "M15": 900, "M30": 1800,
    "H1": 3600, "H4": 14400, "D1": 86400,
}


def spans_weekend(start, end):
    t = start
    while t < end:
        if datetime.fromtimestamp(t, dt_tz.utc).weekday() == 5:
            return True
        t += 3600
    return False


class Command(BaseCommand):
    help = "Report data quality: coverage, gaps, spreads, disconnections."

    def add_arguments(self, parser):
        parser.add_argument("--symbol", default="frxEURUSD")

    def handle(self, *args, **opts):
        symbol = opts["symbol"]
        out = self.stdout.write

        out(f"=== Candle coverage for {symbol} ===")
        for tf, step in SECONDS.items():
            times = list(
                Candle.objects.filter(symbol=symbol, timeframe=tf)
                .order_by("open_time").values_list("open_time", flat=True)
            )
            if not times:
                out(f"{tf}: no data")
                continue
            gaps = [
                (a, b) for a, b in zip(times, times[1:])
                if b - a > step * 3 and not spans_weekend(a + step, b)
            ]
            
            first = f"{datetime.fromtimestamp(times[0], dt_tz.utc):%Y-%m-%d}"
            last = f"{datetime.fromtimestamp(times[-1], dt_tz.utc):%Y-%m-%d}"
            out(f"{tf}: {len(times)} candles, {first} to {last}, "
                f"unexplained gaps: {len(gaps)}")
            for a, b in gaps[:5]:
                out(f"    gap {datetime.fromtimestamp(a + step, dt_tz.utc):%Y-%m-%d %H:%M} -> "
                    f"{datetime.fromtimestamp(b, dt_tz.utc):%Y-%m-%d %H:%M}")

        out("=== Ticks ===")
        stats = Tick.objects.filter(symbol=symbol).aggregate(
            n=Count("id"), first=Min("epoch"), last=Max("epoch"),
            avg_spread=Avg(F("ask") - F("bid")), max_spread=Max(F("ask") - F("bid")),
        )
        out(f"count={stats['n']} avg_spread={stats['avg_spread']} "
            f"max_spread={stats['max_spread']}")

        out("=== Connection events ===")
        for kind in ("connected", "disconnected", "error"):
            out(f"{kind}: {ConnectionEvent.objects.filter(kind=kind).count()}")