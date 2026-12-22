from django.core.management.base import BaseCommand

from ml_lab.models import ModelVersion
from ml_lab.registry import OHLC_ALGO, VOL_ALGO


class Command(BaseCommand):
    help = "List registered model versions."

    def handle(self, *args, **o):
        rows = ModelVersion.objects.all()
        if not rows:
            self.stdout.write("No models registered.")
        for m in rows:
            v = m.metrics
            if m.algorithm == VOL_ALGO:
                detail = (f"skill={v['skill']} hit80={v['coverage_80']} "
                          f"verdict={v['verdict']} rows={v['test_rows']}")
            else:
                detail = (f"acc={v['accuracy']} verdict={v['verdict']} "
                          f"net1x={v['net_expectancy_bp_1x']}bp rows={v['test_rows']}")
            self.stdout.write(f"id={m.pk} {m.name} v{m.version} {m.algorithm} [{m.stage}] {detail}")