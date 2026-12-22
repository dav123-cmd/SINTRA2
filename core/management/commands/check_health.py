import json

from django.core.management.base import BaseCommand

from core.health import LEVELS, run_health


class Command(BaseCommand):
    help = "Print system health. Exit code 1 at or above --fail-on (default critical)."

    def add_arguments(self, parser):
        parser.add_argument("--fail-on", choices=["warning", "critical"], default="critical")
        parser.add_argument("--json", action="store_true")

    def handle(self, *args, **o):
        d = run_health()
        if o["json"]:
            self.stdout.write(json.dumps(d, indent=1, default=str))
        else:
            for c in d["checks"]:
                self.stdout.write(f"{c['status'].upper():<9}{c['group']:<15}{c['name']:<34}{c['detail']}")
            self.stdout.write(f"Overall: {d['overall']}")
        if LEVELS[d["overall"]] >= LEVELS[o["fail_on"]]:
            raise SystemExit(1)