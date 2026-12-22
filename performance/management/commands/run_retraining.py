import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from core.models import ServiceStatus
from ml_lab.models import ModelVersion
from performance.retrain import RetrainError, retrain_due, run_retrain


def set_status(state, detail):
    ServiceStatus.objects.update_or_create(
        name="retraining",
        defaults={"state": state, "detail": detail[:300], "last_heartbeat": timezone.now()})


class Command(BaseCommand):
    help = "Check on an interval whether retraining is justified. Proposals only."

    def add_arguments(self, parser):
        parser.add_argument("--every-hours", type=float, default=24.0)
        parser.add_argument("--incumbent-id", type=int, action="append", default=[],
                            help="Also watch this non-production model")
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **o):
        while True:
            try:
                targets = {m.pk: m for m in ModelVersion.objects.filter(stage="production")}
                for m in (ModelVersion.objects.filter(pk__in=o["incumbent_id"])
                          .exclude(stage="retired")):
                    targets[m.pk] = m
                ran, notes = 0, []
                for mv in targets.values():
                    now = timezone.now()
                    due, why = retrain_due(mv, now)
                    if not due:
                        notes.append(f"{mv}: {why}")
                        continue
                    try:
                        run = run_retrain(mv, now, why)
                        ran += 1
                        self.stdout.write(f"{mv}: run {run.pk} {run.status}, "
                                          f"{run.recommendation or run.detail[:100]}")
                    except RetrainError as exc:
                        notes.append(f"{mv}: {exc}")
                detail = (f"{ran} retrain run(s). " if ran else "") + (notes[0] if notes else "")
                set_status("operational" if targets else "pending",
                           detail or "No models to watch (none in production).")
            except Exception as exc:
                set_status("degraded", f"Failed: {exc}")
                self.stderr.write(f"Failed: {exc}")
            if o["once"]:
                break
            for _ in range(max(1, int(o["every_hours"] * 3600 // 30))):
                time.sleep(30)
                ServiceStatus.objects.filter(name="retraining").update(
                    last_heartbeat=timezone.now())