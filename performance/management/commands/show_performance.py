from django.core.management.base import BaseCommand

from performance.models import PerformanceSnapshot


class Command(BaseCommand):
    help = "Print the latest performance report."

    def handle(self, *args, **o):
        snap = PerformanceSnapshot.objects.first()
        if snap is None:
            self.stdout.write("No snapshot yet. Run refresh_performance.")
            return
        r, w = snap.report, self.stdout.write
        w(f"Snapshot from {snap.created_at:%Y-%m-%d %H:%M} UTC")
        o = r["trades"]["overall"]
        w(f"Paper trades: {o['trades']} (verdict: {o['verdict']})")
        for name, s in r["trades"]["by_strategy"].items():
            w(f"  {name}: {s['trades']} trades, net {s.get('net_pnl')} USD, "
              f"expectancy {s.get('expectancy_r')} R, verdict {s['verdict']}")
        w("Rejected and unsent setups (hypothetical):")
        for cat, c in r["counterfactual"]["by_category"].items():
            w(f"  {cat}: {c['resolved']} resolved, {c['void']} void, "
              f"mean R {c.get('mean_r')}, verdict {c['verdict']}")
        w("Findings:")
        for f in r["findings"] or [{"severity": "info", "message": "None."}]:
            w(f"  [{f['severity']}] {f['message']}")