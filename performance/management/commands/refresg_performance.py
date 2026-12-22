from django.core.management.base import BaseCommand

from performance.service import refresh


class Command(BaseCommand):
    help = "Evaluate rejected setups and build a fresh performance snapshot."

    def handle(self, *args, **o):
        snap = refresh()
        e = snap.report["evidence"]
        self.stdout.write(
            f"Snapshot {snap.pk}: {e['closed_trades']} closed trades "
            f"({e['brain_trades']} brain, {e['manual_trades']} manual), "
            f"{e['counterfactual_resolved']} resolved and {e['counterfactual_void']} void "
            f"rejected setups, {e['direction_forecasts_evaluated']} direction and "
            f"{e['volatility_forecasts_evaluated']} volatility forecasts evaluated.")