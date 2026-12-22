import time
from datetime import timedelta
from django.core.management.base import BaseCommand
from django.utils import timezone
from core.logging_utils import get_logger

log = get_logger("brain")
from central_ai.brain import run_cycle
from central_ai.models import AIState,EngineEvent
from central_ai.state import STATES
from core.models import ServiceStatus

UNHEALTHY = {"INITIALIZING", "CONNECTING", "ERROR", "EMERGENCY_STOP"}


def heartbeat():
    s = AIState.get()
    ServiceStatus.objects.update_or_create(
        name="central_ai",
        defaults={"state": "degraded" if s.state in UNHEALTHY else "operational",
                  "detail": f"{s.state}: {s.detail}"[:300],
                  "last_heartbeat": timezone.now()})


class Command(BaseCommand):
    help = "Run the Central AI cycle. Recommendations only; nothing is executed."

    def add_arguments(self, parser):
        parser.add_argument("--symbol", default="frxEURUSD")
        parser.add_argument("--interval", type=int, default=60)
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **o):
        assert set(UNHEALTHY) <= set(STATES)
        last_prune = 0.0
        while True:
            if time.time() - last_prune > 3600:
                EngineEvent.objects.filter(
                    created_at__lt=timezone.now() - timedelta(days=7)).delete()
                last_prune = time.time()
            try:
                d = run_cycle(o["symbol"])
                if d:
                    self.stdout.write(f"{d.action} {d.timeframe} {d.strategy or '-'}: "
                                      f"{d.explanation[:140]}")
            except Exception as exc:
                log.exception("cycle failed")
                self.stderr.write(f"Cycle failed: {exc}")
            heartbeat()
            if o["once"]:
                break
            for _ in range(max(1, o["interval"] // 5)):
                time.sleep(5)
                heartbeat()