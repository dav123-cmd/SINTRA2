import shutil
import time
from pathlib import Path

from django.conf import settings
from django.db import connection
from django.utils import timezone

LEVELS = {"ok": 0, "warning": 1, "critical": 2}
HEARTBEAT_MAX_AGE = 30
SYMBOL = "frxEURUSD"
GB = 1024 ** 3
# Thresholds are conventions, not tested values.
TICK_WARN, TICK_CRIT = 30, 300
M1_WARN, M1_CRIT = 180, 900
M15_WARN, M15_CRIT = 2700, 5400
BACKUP_WARN_HOURS, BACKUP_CRIT_HOURS = 36, 168

SERVICES = [
    {"name": "market_data", "label": "Tick collector", "command": "collect_ticks",
     "required": True, "market_only": True},
    {"name": "candle_builder", "label": "Candle builder", "command": "build_candles", "required": True},
    {"name": "central_ai", "label": "Central AI", "command": "run_brain", "required": True},
    {"name": "execution_monitor", "label": "Stop and target monitor", "command": "run_monitor",
     "required": True},
    {"name": "maintenance", "label": "Maintenance (backups, retention)", "command": "run_maintenance",
     "required": True},

    {"name": "calendar", "label": "Calendar sync", "command": "run_calendar_sync", "required": False},

    {"name": "scanner", "label": "Scanner recorder", "command": "run_scan", "required": False},
    {"name": "forecaster", "label": "Forecaster", "command": "run_forecasts", "required": False},
    {"name": "performance", "label": "Performance snapshots", "command": "run_performance",
     "required": False},
    {"name": "retraining", "label": "Retraining check", "command": "run_retraining",
     "required": False},
]


def worst(levels):
    return max(levels, key=lambda lv: LEVELS[lv], default="ok")


def freshness_level(age, market_closed, warn, crit):
    if market_closed:
        return "ok" if age is not None else "warning"
    if age is None or age > crit:
        return "critical"
    return "warning" if age > warn else "ok"


def disk_level(free, total):
    pct = free / total * 100 if total else 0
    if free < 1 * GB or pct < 3:
        return "critical"
    if free < 5 * GB or pct < 10:
        return "warning"
    return "ok"


def backup_level(age_hours, failed_since_verified):
    if age_hours is None:
        return "warning"
    if age_hours > BACKUP_CRIT_HOURS:
        return "critical"
    if age_hours > BACKUP_WARN_HOURS or failed_since_verified:
        return "warning"
    return "ok"


def service_check(spec, status, now, market_closed, open_positions):
    """status: a ServiceStatus-like object or None. An open paper position with no
    working stop and target monitor is critical, because nothing enforces its exits."""
    guarded = spec["name"] == "execution_monitor" and open_positions > 0
    bad = "critical" if guarded else "warning"
    hb = status.last_heartbeat if status is not None else None
    age = (now - hb).total_seconds() if hb else None
    base = {"group": "Services", "name": spec["label"], "command": spec["command"],
            "age_seconds": None if age is None else round(age)}
    warn_pos = (f"{open_positions} open position(s) have no stop or target protection. "
                if guarded else "")
    if hb is None:
        if spec["required"]:
            return {**base, "status": bad,
                    "detail": f"{warn_pos}Never started. Run: python manage.py {spec['command']}"}
        return {**base, "status": "ok", "detail": "Optional, not started."}
    if age > HEARTBEAT_MAX_AGE:
        if spec.get("market_only") and market_closed:
            return {**base, "status": "ok", "detail": "Market closed, no ticks to collect."}
        return {**base, "status": bad,
                "detail": f"{warn_pos}Stopped reporting {round(age)}s ago. "
                          f"Run: python manage.py {spec['command']}"}
    if status.state in ("operational", "pending"):
        return {**base, "status": "ok", "detail": status.detail or status.state}
    return {**base, "status": bad, "detail": f"{warn_pos}{status.state}: {status.detail}"[:300]}


def dir_size(path):
    p = Path(path)
    if not p.exists():
        return None
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def check_database():
    start = time.monotonic()
    with connection.cursor() as c:
        c.execute("SELECT 1")
        c.fetchone()
        ms = round((time.monotonic() - start) * 1000)
        c.execute("SELECT pg_database_size(current_database())")
        size = c.fetchone()[0]
    return {"level": "ok" if ms < 500 else "warning", "detail": f"Responding in {ms} ms.",
            "size": size}


def check_redis():
    try:
        import redis
        r = redis.Redis.from_url(settings.REDIS_URL, protocol=2,
                                 socket_connect_timeout=2, socket_timeout=2)
        start = time.monotonic()
        r.ping()
        ms = round((time.monotonic() - start) * 1000)
        used = r.info("memory").get("used_memory_human", "n/a")
        return {"level": "ok", "detail": f"Responding in {ms} ms, memory {used}."}
    except Exception as exc:
        return {"level": "warning",
                "detail": f"Redis is unreachable ({type(exc).__name__}). Live chart "
                          "updates over WebSocket are affected; trading logic is not."}


def table_estimates():
    from central_ai.models import EngineEvent, StateTransition
    from intelligence.models import ScanRecord
    from market_data.models import Candle, Tick
    tables = [m._meta.db_table for m in (Tick, Candle, EngineEvent, StateTransition, ScanRecord)]
    with connection.cursor() as c:
        c.execute("SELECT relname, reltuples::bigint FROM pg_class WHERE relname = ANY(%s)",
                  [tables])
        found = dict(c.fetchall())
    return [{"table": t, "rows_estimate": (found.get(t) if found.get(t, -1) >= 0 else None)}
            for t in tables]


def run_health(now=None):
    from brokers.models import Position
    from execution.models import ExecutionSettings
    from intelligence.scanner import market_sessions
    from market_data.models import Candle, Tick

    from .models import BackupRecord, ServiceStatus, SystemControl

    now = now or timezone.now()
    checks, info = [], {}

    def add(group, name, level, detail, **extra):
        checks.append({"group": group, "name": name, "status": level, "detail": detail, **extra})

    def finish():
        return {"overall": worst([c["status"] for c in checks]), "generated_at": now.isoformat(),
                "market_closed": closed, "checks": checks, "info": info}

    _, closed = market_sessions(now)
    try:
        db = check_database()
        add("Infrastructure", "PostgreSQL", db["level"], db["detail"])
        info["db_size_bytes"] = db["size"]
        db_up = True
    except Exception as exc:
        add("Infrastructure", "PostgreSQL", "critical",
            f"Database query failed ({type(exc).__name__}).")
        db_up = False
    r = check_redis()
    add("Infrastructure", "Redis", r["level"], r["detail"])
    total, _, free = shutil.disk_usage(settings.BASE_DIR)
    add("Infrastructure", "Disk space", disk_level(free, total),
        f"{free / GB:.1f} GB free of {total / GB:.1f} GB ({free / total * 100:.0f}% free).")
    info["disk"] = {"free_bytes": free, "total_bytes": total}
    info["dirs"] = {name: dir_size(path) for name, path in (
        ("models", settings.MODELS_DIR), ("datasets", settings.DATASETS_DIR),
        ("backups", settings.BACKUPS_DIR), ("archives", settings.ARCHIVES_DIR),
        ("logs", settings.LOGS_DIR))}
    if not db_up:
        return finish()

    try:
        info["tables"] = table_estimates()
    except Exception:
        info["tables"] = []

    now_epoch = now.timestamp()
    tick = (Tick.objects.filter(symbol=SYMBOL).order_by("-epoch")
            .values_list("epoch", flat=True).first())
    age = None if tick is None else now_epoch - tick
    add("Data", "Latest tick", freshness_level(age, closed, TICK_WARN, TICK_CRIT),
        "No ticks stored." if age is None else f"{age:.0f}s old"
        + (" (market closed)" if closed else ""))
    for tf, step, warn, crit in (("M1", 60, M1_WARN, M1_CRIT), ("M15", 900, M15_WARN, M15_CRIT)):
        t = (Candle.objects.filter(symbol=SYMBOL, timeframe=tf).order_by("-open_time")
             .values_list("open_time", flat=True).first())
        a = None if t is None else now_epoch - (t + step)
        add("Data", f"Latest {tf} candle", freshness_level(a, closed, warn, crit),
            f"No {tf} candles stored." if a is None
            else f"Closed {a / 60:.0f} min ago" + (" (market closed)" if closed else ""))

    try:
        from intelligence.economic import economic_snapshot
        from intelligence.models import CalendarSync
        econ = economic_snapshot(SYMBOL, now)
        last = CalendarSync.objects.filter(status="success").first()
        if econ["calendar_status"] == "ok":
            src = (f"Last sync {(now - last.created_at).total_seconds() / 3600:.1f}h ago "
                   f"({last.provider})." if last else "Imported from CSV.")
            add("Data", "Economic calendar", "ok",
                f"Covers events until {econ['covered_until'][:16]} UTC. {src}")
        else:
            add("Data", "Economic calendar", "warning",
                f"Calendar status '{econ['calendar_status']}'. Event risk is unknown, so the risk "
                "engine rejects proposals. Run: python manage.py sync_calendar")
    except Exception:
        add("Data", "Economic calendar", "warning", "Could not read the calendar state.")

    open_positions = Position.objects.filter(is_paper=True, status="open").count()
    statuses = {s.name: s for s in ServiceStatus.objects.all()}
    for spec in SERVICES:
        checks.append(service_check(spec, statuses.get(spec["name"]), now, closed, open_positions))

    verified = BackupRecord.objects.filter(kind="db", status="verified").first()
    failed = BackupRecord.objects.filter(kind="db", status="failed").first()
    age_h = None if verified is None else (now - verified.created_at).total_seconds() / 3600
    failed_after = bool(failed and (verified is None or failed.created_at > verified.created_at))
    level = backup_level(age_h, failed_after)
    if verified is None:
        detail = "No verified database backup exists. Run: python manage.py backup_db"
    else:
        detail = f"Last verified backup {age_h:.1f} hours ago ({Path(verified.path).name})."
    if failed_after:
        detail += f" A later attempt failed: {failed.detail[:150]}"
    add("Backups", "Database backup", level, detail)
    files = BackupRecord.objects.filter(kind="files", status="verified").first()
    add("Backups", "Model and dataset files backup", "ok",
        "None yet (optional: backup_db --with-files)." if files is None
        else f"Last verified {(now - files.created_at).total_seconds() / 3600:.1f} hours ago.")

    ctrl = SystemControl.get()
    ex = ExecutionSettings.get()
    add("Safety", "Emergency stop", "warning" if ctrl.emergency_stop else "ok",
        "ACTIVE. New automated trades are blocked." if ctrl.emergency_stop else "Not active.")
    live = settings.LIVE_TRADING_ENABLED or ctrl.live_trading_authorised
    add("Safety", "Live trading flags", "warning" if live else "ok",
        "A live-trading flag is on, but no live execution path exists in SINTRA." if live
        else "Live trading is off in the environment and not authorised.")
    add("Safety", "Execution mode", "ok", f"{ex.mode} (paper only).")
    return finish()