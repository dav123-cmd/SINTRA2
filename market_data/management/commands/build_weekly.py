from datetime import datetime, timedelta, timezone as dt_tz

from django.core.management.base import BaseCommand

from market_data.models import Candle


def week_start(epoch):
    d = datetime.fromtimestamp(epoch, dt_tz.utc)
    monday = (d - timedelta(days=d.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return int(monday.timestamp())


class Command(BaseCommand):
    help = "Build completed W1 candles from stored D1 candles."

    def add_arguments(self, parser):
        parser.add_argument("--symbol", default="frxEURUSD")

    def handle(self, *args, **opts):
        symbol = opts["symbol"]
        daily = Candle.objects.filter(symbol=symbol, timeframe="D1").order_by("open_time")
        weeks = {}
        for c in daily:
            weeks.setdefault(week_start(c.open_time), []).append(c)
        if not weeks:
            self.stderr.write("No D1 candles. Run backfill_candles first.")
            return
        current_week = week_start(int(datetime.now(dt_tz.utc).timestamp()))
        rows = []
        for start, days in weeks.items():
            if start >= current_week:
                continue  # current week is incomplete
            rows.append(Candle(
                symbol=symbol, timeframe="W1", open_time=start,
                open=days[0].open, close=days[-1].close,
                high=max(d.high for d in days), low=min(d.low for d in days),
                source="derived_d1",
            ))
        Candle.objects.bulk_create(rows, ignore_conflicts=True)
        self.stdout.write(f"W1: processed {len(rows)} completed weeks")