from django.core.management.base import BaseCommand

from risk.limits import HARD_LIMITS
from risk.service import get_settings, settings_dict


class Command(BaseCommand):
    help = "Show current risk settings and their hard limits."

    def handle(self, *args, **o):
        for k, v in settings_dict(get_settings()).items():
            lim = HARD_LIMITS.get(k)
            self.stdout.write(f"{k:<30}{v!s:<12}" + (f"hard limit {lim[0]} to {lim[1]}" if lim else ""))