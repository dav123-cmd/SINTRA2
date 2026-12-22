import csv
from datetime import datetime

from django.core.management.base import BaseCommand, CommandError

from intelligence.models import EconomicEvent

IMPACTS = {"low", "medium", "high"}
CATEGORIES = {"economic", "central_bank", "geopolitical"}


class Command(BaseCommand):
    help = "Import calendar events from a CSV you are licensed to use."

    def add_arguments(self, parser):
        parser.add_argument("file")
        parser.add_argument("--provider", default="csv")

    def handle(self, *args, **opts):
        done = skipped = 0
        try:
            fh = open(opts["file"], newline="", encoding="utf-8-sig")
        except OSError as exc:
            raise CommandError(str(exc))
        with fh:
            reader = csv.DictReader(fh)
            need = {"id", "datetime_utc", "currency", "impact", "title"}
            if not need <= set(reader.fieldnames or []):
                raise CommandError(f"CSV needs columns: {sorted(need)}")
            for n, row in enumerate(reader, start=2):
                try:
                    when = datetime.fromisoformat(row["datetime_utc"].strip().replace("Z", "+00:00"))
                    if when.tzinfo is None:
                        raise ValueError("datetime must include a timezone, e.g. ...Z")
                    impact = row["impact"].strip().lower()
                    cur = row["currency"].strip().upper()
                    cat = (row.get("category") or "economic").strip().lower()
                    if impact not in IMPACTS or cat not in CATEGORIES:
                        raise ValueError("bad impact or category")
                    if cur != "ALL" and len(cur) != 3:
                        raise ValueError("bad currency")
                    if not row["id"].strip() or not row["title"].strip():
                        raise ValueError("id and title are required")
                except ValueError as exc:
                    self.stderr.write(f"line {n}: skipped ({exc})")
                    skipped += 1
                    continue
                EconomicEvent.objects.update_or_create(
                    provider=opts["provider"], external_id=row["id"].strip(),
                    defaults={
                        "title": row["title"].strip()[:200], "currency": cur,
                        "category": cat, "impact": impact, "scheduled_at": when,
                        "forecast": (row.get("forecast") or "")[:50],
                        "previous": (row.get("previous") or "")[:50],
                        "actual": (row.get("actual") or "")[:50],
                    },
                )
                done += 1
        self.stdout.write(f"Imported or updated {done}, skipped {skipped}.")