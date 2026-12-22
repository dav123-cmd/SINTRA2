from django.core.management.base import BaseCommand, CommandError

from core.retention import RetentionError, prune_all


class Command(BaseCommand):
    help = "Prune high-volume telemetry. Dry run unless --apply."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--tick-days", type=int)
        parser.add_argument("--event-days", type=int)
        parser.add_argument("--transition-days", type=int)
        parser.add_argument("--scan-days", type=int)

    def handle(self, *args, **o):
        days = {"ticks": o["tick_days"], "engine_events": o["event_days"],
                "state_transitions": o["transition_days"], "scan_records": o["scan_days"]}
        try:
            report = prune_all(apply=o["apply"], days=days)
        except RetentionError as exc:
            raise CommandError(str(exc))
        for name, r in report.items():
            line = f"{name}: {r['matched']} older than the limit"
            if o["apply"]:
                line += f", {r['deleted']} deleted" + (f", archived to {r['file']}" if r.get("file") else "")
            self.stdout.write(line)
        if not o["apply"]:
            self.stdout.write("Dry run. Nothing was deleted. Add --apply to delete.")