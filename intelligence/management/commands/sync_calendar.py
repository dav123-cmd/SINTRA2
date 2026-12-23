from django.core.management.base import BaseCommand, CommandError

from intelligence.calendar_sync import sync_once


class Command(BaseCommand):
    help = "Fetch the economic calendar once from the configured free API providers."

    def add_arguments(self, parser):
        parser.add_argument("--provider", action="append", default=[],
                            help="Try only this provider (finnhub or fmp)")

    def handle(self, *args, **o):
        r = sync_once(providers=o["provider"] or None)
        for a in r["attempts"]:
            self.stdout.write(f"{a['provider']}: {a['status']}. {a['detail']}")
        if not r["ok"]:
            raise CommandError("No provider returned a usable calendar. Existing events were left "
                               "unchanged, and coverage will lapse 24 hours after the last good sync.")