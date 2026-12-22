import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from core.models import ServiceStatus
from performance.service import learning_due, prune_snapshots, refresh


def set_status(state, detail):
    ServiceStatus.objects.update_or_create(
        name="performance",
        defaults={"state": state, "detail": detail[:300], "last_heartbeat": timezone.now()})


class Command(BaseCommand):
    help = "Refresh performance snapshots on an interval."

    def add_arguments(self, parser):
        parser.add_argument("--interval", type=int, default=300)
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **o):
        last_prune = 0.0
        while True:
            try:
                now = timezone.now()
                due, why = learning_due(now)
                if due:
                    snap = refresh(now)
                    self.stdout.write(f"Snapshot {snap.pk}: {why}")
                if time.time() - last_prune > 3600:
                    prune_snapshots(now)
                    last_prune = time.time()
                set_status("operational", "Report is up to date")
            except Exception as exc:
                set_status("degraded", f"Failed: {exc}")
                self.stderr.write(f"Failed: {exc}")
            if o["once"]:
                break
            for _ in range(max(1, o["interval"] // 5)):
                time.sleep(5)
                ServiceStatus.objects.filter(name="performance").update(
                    last_heartbeat=timezone.now())