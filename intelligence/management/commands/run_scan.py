import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from core.models import ServiceStatus
from intelligence.models import ScanRecord
from intelligence.scanner import scan


def set_status(state, detail):
    ServiceStatus.objects.update_or_create(
        name="scanner",
        defaults={"state": state, "detail": detail[:300],
                  "last_heartbeat": timezone.now()},
    )


class Command(BaseCommand):
    help = "Run the market scanner on an interval and store every result."

    def add_arguments(self, parser):
        parser.add_argument("--symbol", default="frxEURUSD")
        parser.add_argument("--interval", type=int, default=300)
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **opts):
        while True:
            try:
                data = scan(opts["symbol"])
                ScanRecord.objects.bulk_create([
                    ScanRecord(symbol=opts["symbol"], timeframe=r["timeframe"],
                               status=r["status"], direction=r.get("direction") or "",
                               score=r.get("score"), quality=r.get("quality") or "",
                               payload=r)
                    for r in data["results"]
                ])
                n = sum(1 for r in data["results"] if r["status"] == "candidate")
                set_status("operational", f"{n} candidates at last scan")
                self.stdout.write(f"Stored {len(data['results'])} rows, {n} candidates.")
            except Exception as exc:
                set_status("degraded", f"Scan failed: {exc}")
                self.stderr.write(f"Scan failed: {exc}")
            if opts["once"]:
                break
            for _ in range(max(1, opts["interval"] // 10)):
                time.sleep(10)
                ServiceStatus.objects.filter(name="scanner").update(
                    last_heartbeat=timezone.now())