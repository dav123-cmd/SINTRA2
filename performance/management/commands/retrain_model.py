from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from ml_lab.models import ModelVersion
from performance.retrain import RetrainError, retrain_due, run_retrain, summary_lines


class Command(BaseCommand):
    help = "Train a challenger for a model, compare it on fresh data, record a recommendation."

    def add_arguments(self, parser):
        parser.add_argument("--incumbent-id", type=int, required=True)
        parser.add_argument("--if-due", action="store_true",
                            help="Run only if a model warning or enough new data justifies it")
        parser.add_argument("--seed", type=int, default=7)

    def handle(self, *args, **o):
        mv = ModelVersion.objects.filter(pk=o["incumbent_id"]).first()
        if mv is None:
            raise CommandError("Unknown model id.")
        now = timezone.now()
        trigger = "manual"
        if o["if_due"]:
            due, why = retrain_due(mv, now)
            if not due:
                self.stdout.write(why)
                return
            trigger = why
        try:
            run = run_retrain(mv, now, trigger, o["seed"])
        except RetrainError as exc:
            raise CommandError(str(exc))
        for line in summary_lines(run):
            self.stdout.write(line)