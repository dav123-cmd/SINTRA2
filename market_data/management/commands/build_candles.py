import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from core.models import ServiceStatus
from market_data.builder import STEPS, aggregate, m1_from_ticks
from market_data.models import Candle, Tick


def set_status(state, detail):
    ServiceStatus.objects.update_or_create(
        name="candle_builder",
        defaults={"state": state, "detail": detail[:300],
                  "last_heartbeat": timezone.now()},
    )


def to_candles(symbol, tf, rows, source):
    return [Candle(symbol=symbol, timeframe=tf, open_time=r["open_time"],
                   open=r["open"], high=r["high"], low=r["low"], close=r["close"],
                   source=source) for r in rows]


def build_once(symbol, lookback_hours):
    now = int(time.time())
    tick_start = (now - lookback_hours * 3600) // 60 * 60
    ticks = list(Tick.objects.filter(symbol=symbol, epoch__gte=tick_start)
                 .order_by("epoch").values_list("epoch", "quote"))
    m1 = m1_from_ticks(ticks, now)
    before = Candle.objects.filter(symbol=symbol).count()
    Candle.objects.bulk_create(to_candles(symbol, "M1", m1, "ticks"),
                               ignore_conflicts=True)

    # Higher timeframes use stored M1 from the start of the UTC day that holds
    # the window start, so D1 periods are never judged on a partial window.
    day_start = tick_start // 86400 * 86400
    stored = list(Candle.objects.filter(symbol=symbol, timeframe="M1",
                                        open_time__gte=day_start)
                  .order_by("open_time")
                  .values("open_time", "open", "high", "low", "close"))
    for tf, step in STEPS.items():
        Candle.objects.bulk_create(
            to_candles(symbol, tf, aggregate(stored, step, now), "derived_m1"),
            ignore_conflicts=True)
    added = Candle.objects.filter(symbol=symbol).count() - before
    return len(ticks), len(m1), added


class Command(BaseCommand):
    help = "Build completed candles from collected ticks."

    def add_arguments(self, parser):
        parser.add_argument("--symbol", default="frxEURUSD")
        parser.add_argument("--interval", type=int, default=30)
        parser.add_argument("--lookback-hours", type=int, default=3,
                            help="Use a large value (e.g. 48) to catch up after downtime")
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **opts):
        while True:
            try:
                n_ticks, n_m1, added = build_once(opts["symbol"], opts["lookback_hours"])
                set_status("operational", f"{added} new candles at last run")
                self.stdout.write(f"{n_ticks} ticks read, {n_m1} complete minutes, "
                                  f"{added} new candles stored.")
            except Exception as exc:
                set_status("degraded", f"Build failed: {exc}")
                self.stderr.write(f"Build failed: {exc}")
            if opts["once"]:
                break
            for _ in range(max(1, opts["interval"] // 5)):
                time.sleep(5)
                ServiceStatus.objects.filter(name="candle_builder").update(
                    last_heartbeat=timezone.now())