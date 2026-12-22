from django.core.management.base import BaseCommand

from execution.service import get_settings, settings_dict


class Command(BaseCommand):
    help = "Show execution settings."

    def handle(self, *args, **o):
        for k, v in settings_dict(get_settings()).items():
            self.stdout.write(f"{k:<28}{v}")