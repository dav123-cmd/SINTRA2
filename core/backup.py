import hashlib
import json
import os
import re
import subprocess
import zipfile
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from .models import BackupRecord

TIMEOUT = 3600
KEY_TABLES = ("market_data_candle", "central_ai_decision")  # a readable dump must list these
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


class BackupError(Exception):
    pass


def db_conf():
    return settings.DATABASES["default"]


def pg_tool(name):
    folder = os.environ.get("PG_BIN_DIR", "")
    exe = name + (".exe" if os.name == "nt" else "")
    return str(Path(folder) / exe) if folder else name


def pg_env():
    env = os.environ.copy()
    env["PGPASSWORD"] = str(db_conf().get("PASSWORD") or "")  # never placed on a command line
    return env


def conn_args():
    c = db_conf()
    return ["-h", str(c.get("HOST") or "127.0.0.1"), "-p", str(c.get("PORT") or "5432"),
            "-U", str(c["USER"]), "--no-password"]


def run(cmd, timeout=TIMEOUT):
    try:
        return subprocess.run(cmd, env=pg_env(), capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise BackupError(f"{Path(cmd[0]).name} was not found. Install the PostgreSQL client "
                          "tools or set PG_BIN_DIR in .env.")
    except subprocess.TimeoutExpired:
        raise BackupError(f"{Path(cmd[0]).name} timed out.")


def tail(text, n=300):
    return (text or "").strip()[-n:]


def file_sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _verify_db(rec):
    p = run([pg_tool("pg_restore"), "--list", rec.path])
    if p.returncode != 0:
        raise BackupError("pg_restore cannot read this file: " + tail(p.stderr))
    lines = [ln for ln in p.stdout.splitlines() if "TABLE DATA" in ln]
    missing = [t for t in KEY_TABLES if not any(t in ln for ln in lines)]
    if missing:
        raise BackupError("The dump does not list data for: " + ", ".join(missing))
    return f"{len(lines)} tables with data"


def _verify_files(rec):
    with zipfile.ZipFile(rec.path) as z:
        bad = z.testzip()
        if bad:
            raise BackupError(f"Corrupt entry in the zip: {bad}")
        manifest = json.loads(z.read("manifest.json"))
        for m in manifest:
            h = hashlib.sha256()
            with z.open(m["path"]) as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            if h.hexdigest() != m["sha256"]:
                raise BackupError(f"{m['path']} does not match its manifest hash.")
    return f"{len(manifest)} files"


def verify_record(rec):
    path = Path(rec.path)
    try:
        if not path.exists():
            raise BackupError("The backup file is missing.")
        if rec.sha256 and file_sha(path) != rec.sha256:
            raise BackupError("The file does not match its recorded hash.")
        detail = _verify_db(rec) if rec.kind == "db" else _verify_files(rec)
    except (BackupError, zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
        rec.status, rec.detail = "failed", str(exc)[:500]
        rec.save()
        raise BackupError(str(exc)) from None
    rec.status, rec.detail, rec.verified_at = "verified", detail, timezone.now()
    rec.save()
    return rec


def _discard(rec, path, exc):
    Path(path).unlink(missing_ok=True)
    rec.status, rec.detail = "failed", str(exc)[:500]
    rec.save()


def _new_record(kind, now, ext):
    folder = Path(settings.BACKUPS_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    rec = BackupRecord.objects.create(kind=kind, status="running", db_name=db_conf()["NAME"])
    path = folder / f"sintra_{kind}_{now:%Y%m%d_%H%M%S}_{rec.pk}.{ext}"
    rec.path = str(path)
    rec.save()
    return rec, path


def backup_database(now=None, keep=14):
    now = now or timezone.now()
    rec, path = _new_record("db", now, "dump")
    try:
        p = run([pg_tool("pg_dump"), *conn_args(), "-d", db_conf()["NAME"], "-Fc", "-f", str(path)])
        if p.returncode != 0:
            raise BackupError("pg_dump failed: " + tail(p.stderr))
        rec.size_bytes, rec.sha256, rec.status = path.stat().st_size, file_sha(path), "created"
        rec.save()
        verify_record(rec)
    except Exception as exc:
        _discard(rec, path, exc)
        if isinstance(exc, BackupError):
            raise
        raise BackupError(f"{type(exc).__name__}: {exc}") from exc
    if keep:
        prune_backups(keep)
    return rec


def backup_files(now=None):
    now = now or timezone.now()
    rec, path = _new_record("files", now, "zip")
    sources = (("models", Path(settings.MODELS_DIR)), ("datasets", Path(settings.DATASETS_DIR)))
    try:
        manifest = []
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for label, root in sources:
                if not root.exists():
                    continue
                for f in sorted(root.rglob("*")):
                    if f.is_file():
                        arc = f"{label}/{f.relative_to(root).as_posix()}"
                        z.write(f, arc)
                        manifest.append({"path": arc, "sha256": file_sha(f),
                                         "size": f.stat().st_size})
            z.writestr("manifest.json", json.dumps(manifest, indent=1))
        rec.size_bytes, rec.sha256, rec.status = path.stat().st_size, file_sha(path), "created"
        rec.save()
        verify_record(rec)
    except Exception as exc:
        _discard(rec, path, exc)
        if isinstance(exc, BackupError):
            raise
        raise BackupError(f"{type(exc).__name__}: {exc}") from exc
    return rec


def prune_backups(keep):
    """Keep the newest verified backups of each kind. The newest one is never removed."""
    removed = 0
    keep = int(keep or 0)
    if keep == 0:
        return 0
    keep = max(keep, 1)
    for kind in ("db", "files"):
        verified = list(BackupRecord.objects.filter(kind=kind, status="verified").order_by("-id"))
        for rec in verified[max(keep, 1):]:
            Path(rec.path).unlink(missing_ok=True)
            rec.status, rec.detail = "pruned", "Removed by backup retention."
            rec.save()
            removed += 1
    return removed


def restore_database(rec, target_db, overwrite_live=False):
    """Restore a verified backup. By default into a NEW database. Overwriting the
    live database needs overwrite_live=True and takes a safety backup first."""
    if rec.kind != "db":
        raise BackupError("Only database backups can be restored here.")
    if rec.status != "verified":
        raise BackupError("This backup is not verified. Run verify_backup first.")
    if not NAME_RE.match(target_db or ""):
        raise BackupError("Invalid database name.")
    live = db_conf()["NAME"]
    if target_db == live and not overwrite_live:
        raise BackupError("That is the live database. Restoring over it needs the explicit "
                          "overwrite options.")
    if overwrite_live and target_db != live:
        raise BackupError("Overwrite mode only applies to the live database.")
    verify_record(rec)  # re-check the hash and readability right before use

    safety_id = None
    if overwrite_live:
        safety_id = backup_database(keep=0).pk  # aborts the restore if this fails
        extra = ["--clean", "--if-exists", "--no-owner", "--no-privileges"]
    else:
        exists = run([pg_tool("psql"), *conn_args(), "-d", "postgres", "-tAc",
                      f"SELECT 1 FROM pg_database WHERE datname = '{target_db}'"])
        if exists.returncode != 0:
            raise BackupError("Could not check existing databases: " + tail(exists.stderr))
        if exists.stdout.strip() == "1":
            raise BackupError(f"Database '{target_db}' already exists. Choose another name.")
        created = run([pg_tool("psql"), *conn_args(), "-d", "postgres", "-v", "ON_ERROR_STOP=1",
                       "-c", f'CREATE DATABASE "{target_db}"'])
        if created.returncode != 0:
            raise BackupError("Could not create the database: " + tail(created.stderr))
        extra = ["--no-owner", "--no-privileges"]

    p = run([pg_tool("pg_restore"), *conn_args(), "-d", target_db, *extra, rec.path])
    if p.returncode != 0:
        hint = (f" The live database may be partly restored. The safety backup (record "
                f"{safety_id}) is in the backups folder." if overwrite_live else "")
        raise BackupError("pg_restore reported errors: " + tail(p.stderr) + hint)
    counts = run([pg_tool("psql"), *conn_args(), "-d", target_db, "-tAc",
                  "SELECT (SELECT count(*) FROM market_data_candle) || '|' || "
                  "(SELECT count(*) FROM central_ai_decision)"])
    candles = decisions = None
    if counts.returncode == 0 and "|" in counts.stdout:
        a, b = counts.stdout.strip().split("|")[:2]
        candles, decisions = int(a), int(b)
    return {"target": target_db, "candles": candles, "decisions": decisions,
            "safety_backup_id": safety_id}