from django.core.management.base import BaseCommand, CommandError

from accounts.models import AuditLog
from core.backup import BackupError, db_conf, restore_database
from core.models import BackupRecord


class Command(BaseCommand):
    help = ("Restore a verified backup. Default: into a NEW database for inspection. "
            "Overwriting the live database needs --overwrite-live, --confirm-name and "
            "--services-stopped.")

    def add_arguments(self, parser):
        parser.add_argument("--id", type=int, default=0, help="Backup record id; default latest verified")
        parser.add_argument("--target-db", default="")
        parser.add_argument("--overwrite-live", action="store_true")
        parser.add_argument("--confirm-name", default="")
        parser.add_argument("--services-stopped", action="store_true",
                            help="Confirms every SINTRA process (web, brain, monitor, collectors) is stopped")

    def handle(self, *args, **o):
        live = db_conf()["NAME"]
        qs = BackupRecord.objects.filter(kind="db", status="verified")
        rec = qs.filter(pk=o["id"]).first() if o["id"] else qs.first()
        if rec is None:
            raise CommandError("No verified database backup found.")
        if o["overwrite_live"]:
            if o["confirm_name"] != live or not o["services_stopped"]:
                raise CommandError(
                    f"Overwriting the live database '{live}' needs: --overwrite-live "
                    f"--confirm-name {live} --services-stopped")
            target = live
        else:
            target = o["target_db"] or f"{live}_restore_check"
        try:
            r = restore_database(rec, target, overwrite_live=o["overwrite_live"])
        except BackupError as exc:
            raise CommandError(str(exc))
        try:
            AuditLog.objects.create(user=None, action="database_restored", target=target,
                                    metadata={"backup_id": rec.pk, "overwrite_live": o["overwrite_live"]})
        except Exception:
            pass  # the restored schema may not contain the audit table
        w = self.stdout.write
        w(f"Restored backup {rec.pk} into '{r['target']}'. Candles: {r['candles']}, decisions: {r['decisions']}.")
        if r["safety_backup_id"]:
            w(f"A safety backup of the previous live data was taken first (record {r['safety_backup_id']}). "
              "That record may not appear in the restored database, but its file is in the backups folder.")
            w("Restart every process after checking the data.")
        else:
            w(f"Inspect it, then remove it with: DROP DATABASE \"{r['target']}\";")