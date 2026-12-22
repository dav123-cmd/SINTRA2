import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from core.models import ServiceStatus
from intelligence.calendar_sync import sync_once

RETRY_MINUTES = 30


def set_status(state, detail):
    ServiceStatus.objects.update_or_create(
        name="calendar",
        defaults={"state": state, "detail": detail[:300], "last_heartbeat": timezone.now()})


class Command(BaseCommand):
    help = "Keep the economic calendar up to date automatically."

    def add_arguments(self, parser):
        parser.add_argument("--every-hours", type=float, default=4.0)
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **o):
        while True:
            ok = False
            try:
                r = sync_once()
                ok = r["ok"]
                last = r["attempts"][-1]
                set_status("operational" if ok else "degraded", f"{last['provider']}: {last['detail']}")
                self.stdout.write(" | ".join(f"{a['provider']} {a['status']}" for a in r["attempts"]))
            except Exception as exc:
                set_status("degraded", f"Sync crashed: {type(exc).__name__}")
                self.stderr.write(f"Sync crashed: {type(exc).__name__}")
            if o["once"]:
                break
            wait = o["every_hours"] * 3600 if ok else RETRY_MINUTES * 60
            for _ in range(max(1, int(wait // 30))):
                time.sleep(30)
                ServiceStatus.objects.filter(name="calendar").update(last_heartbeat=timezone.now())