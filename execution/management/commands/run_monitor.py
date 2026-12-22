import time

from django.core.management.base import BaseCommand
from django.utils import timezone
from core.logging_utils import get_logger

log = get_logger("monitor")
from central_ai.telemetry import log_engine
from core.models import ServiceStatus
from execution.monitor import check_positions, emergency_sweep
from execution.service import expire_requests


def set_status(state, detail):
    ServiceStatus.objects.update_or_create(
        name="execution_monitor",
        defaults={"state": state, "detail": detail[:300], "last_heartbeat": timezone.now()})


class Command(BaseCommand):
    help = "Enforce stop-loss and take-profit, expire approvals, apply the emergency policy."

    def add_arguments(self, parser):
        parser.add_argument("--interval", type=int, default=3)
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **o):
        while True:
            try:
                expire_requests()
                sweep = emergency_sweep()
                res = check_positions()
                if res["closed"] or sweep["closed"] or sweep["cancelled"]:
                    msg = (f"{res['closed'] + sweep['closed']} positions closed, "
                           f"{sweep['cancelled']} requests cancelled")
                    log_engine("execution", msg)
                    self.stdout.write(msg)
                missing = res["no_price"]
                if missing:
                    set_status("degraded", f"{missing} open position(s) cannot be checked: "
                                           "no fresh price, so stops and targets are not active.")
                elif res["monitored"]:
                    set_status("operational", f"{res['monitored']} open position(s) monitored.")
                else:
                    set_status("operational", "No open paper positions.")
            except Exception as exc:
                log.exception("monitor failed")
                set_status("degraded", f"Monitor failed: {exc}")
                self.stderr.write(f"Monitor failed: {exc}")
            if o["once"]:
                break
            time.sleep(o["interval"])