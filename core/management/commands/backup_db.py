from django.core.management.base import BaseCommand, CommandError

from core.backup import BackupError, backup_database, backup_files


class Command(BaseCommand):
    help = "Back up the database (and optionally model and dataset files). Verified after writing."

    def add_arguments(self, parser):
        parser.add_argument("--with-files", action="store_true")
        parser.add_argument("--keep", type=int, default=14,
                            help="Verified backups to keep per kind (0 disables pruning)")

    def handle(self, *args, **o):
        try:
            rec = backup_database(keep=o["keep"])
            self.stdout.write(f"Database backup verified ({rec.detail}): {rec.path}")
            self.stdout.write(f"Size {rec.size_bytes / 1e6:.1f} MB, sha256 {rec.sha256[:16]}...")
            if o["with_files"]:
                f = backup_files()
                self.stdout.write(f"Files backup verified ({f.detail}): {f.path}")
        except BackupError as exc:
            raise CommandError(str(exc))
        self.stdout.write("Copy the backups folder off this machine, or one disk failure loses everything.")