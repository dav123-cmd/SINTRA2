import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from core.models import ServiceStatus
from ml_lab.forecasting import (ForecastError, evaluate_ohlc_pending, evaluate_pending,
                                evaluate_vol_pending, make_forecast, make_ohlc_forecast,
                                make_vol_forecast)
from ml_lab.models import ModelVersion
from ml_lab.registry import OHLC_ALGO, VOL_ALGO


def set_status(state, detail):
    ServiceStatus.objects.update_or_create(
        name="forecaster",
        defaults={"state": state, "detail": detail[:300], "last_heartbeat": timezone.now()})


class Command(BaseCommand):
    help = "Forecast with production models (and explicitly named research models), then evaluate."

    def add_arguments(self, parser):
        parser.add_argument("--model-id", type=int, action="append", default=[],
                            help="Also forecast with this non-retired model, in research mode")
        parser.add_argument("--interval", type=int, default=30)
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **o):
        last_msg = {}
        while True:
            try:
                targets = {m.pk: m for m in ModelVersion.objects.filter(stage="production")}
                for m in ModelVersion.objects.filter(pk__in=o["model_id"]).exclude(stage="retired"):
                    targets[m.pk] = m
                made, notes = 0, []
                for mv in targets.values():
                    research = mv.pk in o["model_id"]
                    try:
                        if mv.algorithm == VOL_ALGO:
                            f = make_vol_forecast(mv, allow_research=research)
                            line = f and (f"Volatility forecast {mv} [{f.mode}]: median range "
                                          f"{f.q50:.2f} ATR, 80% interval {f.q10:.2f} to {f.q90:.2f}")
                        elif mv.algorithm == OHLC_ALGO:
                            f = make_ohlc_forecast(mv, allow_research=research)
                            line = f and (f"OHLC forecast {mv} [{f.mode}]: {f.horizon} candles, "
                                          f"last-horizon median close "
                                          f"{f.horizons[-1]['close'][1]:+.2f} ATR from the base close")
                        else:
                            f = make_forecast(mv, allow_research=research)
                            line = f and (f"Forecast {mv} [{f.mode}] predicted {f.predicted}, "
                                          f"confidence {f.confidence:.2f}")
                        if f:
                            made += 1
                            self.stdout.write(line)
                    except ForecastError as exc:
                        notes.append(f"{mv}: {exc}")
                        if last_msg.get(mv.pk) != str(exc):
                            self.stdout.write(f"Skipped {mv}: {exc}")
                            last_msg[mv.pk] = str(exc)
                a, b, c = evaluate_pending(), evaluate_vol_pending(), evaluate_ohlc_pending()
                evaluated = a["evaluated"] + b["evaluated"] + c["evaluated"]
                pending = a["pending"] + b["pending"] + c["pending"]
                if not targets:
                    set_status("pending", "No production model and no --model-id given")
                else:
                    detail = f"{made} new, {evaluated} evaluated, {pending} pending"
                    set_status("operational", detail + (f"; waiting: {notes[0]}" if notes else ""))
            except Exception as exc:
                set_status("degraded", f"Forecaster failed: {exc}")
                self.stderr.write(f"Forecaster failed: {exc}")
            if o["once"]:
                break
            for _ in range(max(1, o["interval"] // 5)):
                time.sleep(5)
                ServiceStatus.objects.filter(name="forecaster").update(
                    last_heartbeat=timezone.now())