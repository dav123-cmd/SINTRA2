from django.core.management.base import BaseCommand

from risk.engine import Proposal
from risk.service import evaluate


class Command(BaseCommand):
    help = "Run a manual paper proposal through the risk engine. Stores the verdict."

    def add_arguments(self, parser):
        parser.add_argument("--side", required=True, choices=["buy", "sell"])
        parser.add_argument("--symbol", default="frxEURUSD")
        parser.add_argument("--timeframe", default="M15")
        parser.add_argument("--stop", type=float)
        parser.add_argument("--tp", type=float)

    def handle(self, *args, **o):
        v = evaluate(Proposal(symbol=o["symbol"], side=o["side"], timeframe=o["timeframe"],
                              origin="manual", stop_loss=o["stop"], take_profit=o["tp"]))
        for c in v.checks:
            self.stdout.write(f"{'PASS' if c['passed'] else 'FAIL'}  {c['name']:<16}{c['detail']}")
        for a in v.adjustments:
            self.stdout.write(f"ADJUSTED  {a}")
        if v.approved:
            self.stdout.write(f"APPROVED {v.volume} lots, stop {v.stop_loss}, target {v.take_profit}, "
                              f"risk {v.risk_money} USD, expires {v.expires_at:%H:%M:%S} UTC. "
                              "Nothing was executed.")
        else:
            self.stdout.write(f"REJECTED ({len(v.reasons)} failing checks). Nothing was executed.")