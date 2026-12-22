import gzip
import hashlib
import json
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from accounts.models import AuditLog
from central_ai.models import EngineEvent, StateTransition
from intelligence.models import ScanRecord
from market_data.models import Tick

DEFAULT_DAYS = {"ticks": 60, "engine_events": 7, "state_transitions": 90, "scan_records": 30}
MIN_DAYS = {"ticks": 7, "engine_events": 1, "state_transitions": 30, "scan_records": 7}
BATCH = 50_000
ARCHIVE_LIMIT = 200_000
TRANSITION_FIELDS = ["id", "from_state", "to_state", "reason", "created_at"]
SCAN_FIELDS = ["id", "symbol", "timeframe", "status", "direction", "score", "quality",
               "payload", "created_at"]


class RetentionError(Exception):
    pass


def resolve_days(days):
    out = dict(DEFAULT_DAYS)
    out.update({k: v for k, v in (days or {}).items() if v is not None})
    for k, v in out.items():
        if v < MIN_DAYS[k]:
            raise RetentionError(f"{k} must be kept at least {MIN_DAYS[k]} days.")
    return out


def prune_ticks(days, apply, now):
    cutoff = int(now.timestamp() - days * 86400)
    matched = Tick.objects.filter(epoch__lt=cutoff).count()
    deleted = 0
    if apply:
        while True:
            ids = list(Tick.objects.filter(epoch__lt=cutoff).values_list("pk", flat=True)[:BATCH])
            if not ids:
                break
            deleted += Tick.objects.filter(pk__in=ids).delete()[0]
    return {"matched": matched, "deleted": deleted}


def prune_simple(model, days, apply, now):
    qs = model.objects.filter(created_at__lt=now - timezone.timedelta(days=days))
    matched = qs.count()
    return {"matched": matched, "deleted": qs.delete()[0] if apply and matched else 0}


def archive_then_delete(qs, name, fields, apply, now):
    """Write the rows to a gzip JSONL file, re-read it to check the row count, and only
    then delete exactly those rows. Bounded per run; the next run continues."""
    matched = qs.count()
    out = {"matched": matched, "archived": 0, "deleted": 0, "file": None}
    if not matched or not apply:
        return out
    rows = list(qs.order_by("pk").values(*fields)[:ARCHIVE_LIMIT])
    first, last = rows[0]["id"], rows[-1]["id"]
    folder = Path(settings.ARCHIVES_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}_{first}-{last}_{now:%Y%m%d_%H%M%S}.jsonl.gz"
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, default=str) + "\n")
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        n = sum(1 for line in fh if json.loads(line))
    if n != len(rows):
        path.unlink(missing_ok=True)
        raise RetentionError(f"Archive check failed for {name}: wrote {n} of {len(rows)} rows.")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_name(path.name + ".sha256").write_text(f"{digest}  {path.name}\n")
    out.update(archived=len(rows), file=path.name,
               deleted=qs.filter(pk__lte=last).delete()[0])
    return out


def prune_all(apply=False, days=None, now=None):
    d = resolve_days(days)
    now = now or timezone.now()

    def cut(key):
        return now - timezone.timedelta(days=d[key])

    report = {
        "ticks": prune_ticks(d["ticks"], apply, now),
        "engine_events": prune_simple(EngineEvent, d["engine_events"], apply, now),
        "state_transitions": archive_then_delete(
            StateTransition.objects.filter(created_at__lt=cut("state_transitions")),
            "state_transitions", TRANSITION_FIELDS, apply, now),
        "scan_records": archive_then_delete(
            ScanRecord.objects.filter(created_at__lt=cut("scan_records")),
            "scan_records", SCAN_FIELDS, apply, now),
    }
    if apply and any(v["deleted"] for v in report.values()):
        AuditLog.objects.create(
            user=None, action="data_pruned", target="retention",
            metadata={"days": d, **{k: {"deleted": v["deleted"], "file": v.get("file")}
                                    for k, v in report.items()}})
    return report