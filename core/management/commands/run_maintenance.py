import time
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts.models import AuditLog
from core.backup import BackupError, backup_database, backup_files
from core.logging_utils import get_logger
from core.models import BackupRecord, ServiceStatus
from core.retention import prune_all

log = get_logger("maintenance")


def set_status(state, detail):
    ServiceStatus.objects.update_or_create(
        name="maintenance",
        defaults={"state": state, "detail": detail[:300], "last_heartbeat": timezone.now()})


def backup_due(now, hours):
    last = BackupRecord.objects.filter(kind="db", status="verified").first()
    if last is not None and now - last.created_at < timedelta(hours=hours):
        return False
    recent_fail = BackupRecord.objects.filter(
        kind="db", status="failed", created_at__gte=now - timedelta(hours=1)).exists()
    return not recent_fail  # after a failure, wait an hour before trying again


def prune_due(now):
    last = AuditLog.objects.filter(action="data_pruned").first()
    return last is None or now - last.created_at >= timedelta(hours=24)


class Command(BaseCommand):
    help = "Take scheduled backups and prune telemetry. Run it as its own process."

    def add_arguments(self, parser):
        parser.add_argument("--backup-hours", type=float, default=24.0)
        parser.add_argument("--keep", type=int, default=14)
        parser.add_argument("--with-files", action="store_true")
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **o):
        while True:
            state, notes = "operational", []
            try:
                now = timezone.now()
                if backup_due(now, o["backup_hours"]):
                    try:
                        backup_database(now, keep=o["keep"])
                        if o["with_files"]:
                            backup_files(now)
                        notes.append("backup done")
                    except BackupError as exc:
                        state = "degraded"
                        notes.append(f"backup failed: {exc}")
                        log.error("backup failed", extra={"fields": {"error": str(exc)}})
                if prune_due(now):
                    report = prune_all(apply=True)
                    notes.append("retention ran")
                    log.info("retention", extra={"fields": {k: v["deleted"] for k, v in report.items()}})
                last = BackupRecord.objects.filter(kind="db", status="verified").first()
                notes.append("no verified backup yet" if last is None
                             else f"last verified backup {(now - last.created_at).total_seconds() / 3600:.1f}h ago")
            except Exception as exc:
                state = "degraded"
                notes.append(f"failed: {exc}")
                log.exception("maintenance failed")
            set_status(state, "; ".join(notes))
            self.stdout.write("; ".join(notes))
            if o["once"]:
                break
            for _ in range(60):
                time.sleep(30)
                ServiceStatus.objects.filter(name="maintenance").update(last_heartbeat=timezone.now())