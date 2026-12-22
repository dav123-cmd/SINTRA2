from django.core.management.base import BaseCommand, CommandError

from core.backup import BackupError, verify_record
from core.models import BackupRecord


class Command(BaseCommand):
    help = "Re-verify a backup file (hash and readability)."

    def add_arguments(self, parser):
        parser.add_argument("--id", type=int, default=0, help="Backup record id; default latest")

    def handle(self, *args, **o):
        qs = BackupRecord.objects.exclude(status__in=["pruned", "running"])
        rec = qs.filter(pk=o["id"]).first() if o["id"] else qs.filter(kind="db").first()
        if rec is None:
            raise CommandError("No such backup.")
        try:
            verify_record(rec)
        except BackupError as exc:
            raise CommandError(f"Backup {rec.pk} FAILED verification: {exc}")
        self.stdout.write(f"Backup {rec.pk} verified: {rec.detail}")