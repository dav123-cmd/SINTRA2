from django.test import TestCase

# Create your tests here.
import gzip
import json
import logging
import os
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone as tz
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from accounts.models import AuditLog, User
from central_ai.models import EngineEvent, StateTransition
from intelligence.models import ScanRecord
from market_data.models import Tick

from . import backup as bk
from .health import (SERVICES, backup_level, disk_level, freshness_level, run_health,
                     service_check, worst, GB)
from .logging_utils import JsonFormatter
from .models import BackupRecord, ServiceStatus, SystemControl
from .retention import RetentionError, archive_then_delete, prune_all, prune_ticks
from .throttles import ControlThrottle

NOW = datetime(2026, 12, 23, 14, 0, tzinfo=tz.utc)  # a Wednesday, market open
SPEC = {s["name"]: s for s in SERVICES}


def R(rc=0, out="", err=""):
    return SimpleNamespace(returncode=rc, stdout=out, stderr=err)


TOC = "\n".join(["; Archive", "1; 0 1 TABLE DATA public market_data_candle u",
                 "2; 0 2 TABLE DATA public central_ai_decision u"])


class FakePg:
    """Stands in for pg_dump, pg_restore and psql."""
    def __init__(self, dump_rc=0, toc=TOC, restore_rc=0, db_exists=False):
        self.calls, self.dump_rc, self.toc = [], dump_rc, toc
        self.restore_rc, self.db_exists = restore_rc, db_exists

    def __call__(self, cmd, timeout=3600):
        self.calls.append(list(cmd))
        tool = Path(cmd[0]).name.replace(".exe", "")
        if tool == "pg_dump":
            if self.dump_rc:
                return R(self.dump_rc, "", "pg_dump: error: connection failed")
            Path(cmd[cmd.index("-f") + 1]).write_bytes(b"PGDMP-fake-%d" % len(self.calls))
            return R()
        if tool == "pg_restore":
            if "--list" in cmd:
                return R(0, self.toc)
            return R(self.restore_rc, "", "" if not self.restore_rc else "boom")
        sql = cmd[-1]
        if "pg_database" in sql:
            return R(0, "1\n" if self.db_exists else "")
        if "count(*)" in sql:
            return R(0, "5|7\n")
        return R()

    def tools(self):
        return [Path(c[0]).name.replace(".exe", "") for c in self.calls]


class BackupBase(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        ov = override_settings(BACKUPS_DIR=self.tmp / "b", MODELS_DIR=self.tmp / "m",
                               DATASETS_DIR=self.tmp / "d", ARCHIVES_DIR=self.tmp / "a")
        ov.enable()
        self.addCleanup(ov.disable)

    def patched(self, **kw):
        fake = FakePg(**kw)
        p = patch("core.backup.run", fake)
        p.start()
        self.addCleanup(p.stop)
        return fake


class DatabaseBackupTests(BackupBase):
    def test_backup_is_hashed_verified_and_recorded(self):
        fake = self.patched()
        rec = bk.backup_database()
        self.assertEqual((rec.status, rec.kind), ("verified", "db"))
        self.assertTrue(Path(rec.path).exists())
        self.assertEqual(rec.sha256, bk.file_sha(rec.path))
        self.assertIn("2 tables with data", rec.detail)
        self.assertEqual(fake.tools(), ["pg_dump", "pg_restore"])
        self.assertIsNotNone(rec.verified_at)

    def test_pg_dump_failure_leaves_no_file_and_a_failed_record(self):
        self.patched(dump_rc=1)
        with self.assertRaises(bk.BackupError):
            bk.backup_database()
        rec = BackupRecord.objects.get()
        self.assertEqual(rec.status, "failed")
        self.assertIn("connection failed", rec.detail)
        self.assertFalse(Path(rec.path).exists())

    def test_dump_missing_key_tables_fails_verification(self):
        self.patched(toc="; Archive\n1; 0 1 TABLE DATA public market_data_candle u")
        with self.assertRaises(bk.BackupError) as cm:
            bk.backup_database()
        self.assertIn("central_ai_decision", str(cm.exception))
        self.assertEqual(BackupRecord.objects.get().status, "failed")

    def test_tampered_file_fails_the_hash_check(self):
        self.patched()
        rec = bk.backup_database()
        with open(rec.path, "ab") as fh:
            fh.write(b"x")
        with self.assertRaises(bk.BackupError) as cm:
            bk.verify_record(rec)
        self.assertIn("hash", str(cm.exception))
        rec.refresh_from_db()
        self.assertEqual(rec.status, "failed")

    def test_two_backups_in_the_same_second_do_not_collide(self):
        self.patched()
        a, b = bk.backup_database(NOW), bk.backup_database(NOW)
        self.assertNotEqual(a.path, b.path)

    def test_pruning_keeps_the_newest_verified_and_deletes_the_rest(self):
        self.patched()
        recs = [bk.backup_database(keep=0) for _ in range(4)]
        self.assertEqual(bk.prune_backups(2), 2)
        status = {r.pk: BackupRecord.objects.get(pk=r.pk).status for r in recs}
        self.assertEqual([status[r.pk] for r in recs], ["pruned", "pruned", "verified", "verified"])
        self.assertFalse(Path(recs[0].path).exists())
        self.assertTrue(Path(recs[3].path).exists())
        self.assertEqual(bk.prune_backups(0), 1)  # keep=0 is treated as keep 1, never delete the last

    def test_password_goes_in_the_environment_never_the_command_line(self):
        pw = str(bk.db_conf().get("PASSWORD") or "")
        self.assertEqual(bk.pg_env()["PGPASSWORD"], pw)
        args = bk.conn_args()
        self.assertIn("--no-password", args)
        if pw:
            self.assertNotIn(pw, args)

    def test_pg_bin_dir_is_used(self):
        with patch.dict(os.environ, {"PG_BIN_DIR": "/opt/pg/bin"}):
            self.assertEqual(Path(bk.pg_tool("pg_dump")).parent, Path("/opt/pg/bin"))


class FilesBackupTests(BackupBase):
    def test_roundtrip_and_tamper_detection(self):
        for d, name in (("m", "model_v1.joblib"), ("d", "set.csv")):
            (self.tmp / d).mkdir()
            (self.tmp / d / name).write_bytes(b"content-" + name.encode())
        rec = bk.backup_files()
        self.assertEqual((rec.status, rec.detail), ("verified", "2 files"))
        with zipfile.ZipFile(rec.path) as z:
            self.assertEqual({e["path"] for e in json.loads(z.read("manifest.json"))},
                             {"models/model_v1.joblib", "datasets/set.csv"})
        with zipfile.ZipFile(rec.path, "a") as z:  # corrupt the file by appending a changed member
            pass
        Path(rec.path).write_bytes(Path(rec.path).read_bytes()[:-5])
        with self.assertRaises(bk.BackupError):
            bk.verify_record(rec)

    def test_empty_sources_still_make_a_valid_backup(self):
        self.assertEqual(bk.backup_files().detail, "0 files")


class RestoreTests(BackupBase):
    def setUp(self):
        super().setUp()
        self.fake = self.patched()
        self.rec = bk.backup_database()
        self.live = bk.db_conf()["NAME"]

    def test_default_restore_creates_a_new_database(self):
        out = bk.restore_database(self.rec, "restore_check")
        self.assertEqual((out["target"], out["candles"], out["decisions"]), ("restore_check", 5, 7))
        create = next(c for c in self.fake.calls if "CREATE DATABASE" in c[-1])
        self.assertIn('"restore_check"', create[-1])
        restore = [c for c in self.fake.calls if Path(c[0]).name.startswith("pg_restore")
                   and "--list" not in c][-1]
        self.assertEqual(restore[restore.index("-d") + 1], "restore_check")
        self.assertIn("--no-owner", restore)
        self.assertNotIn("--clean", restore)

    def test_refusals(self):
        with self.assertRaises(bk.BackupError):
            bk.restore_database(self.rec, self.live)           # live without the flag
        with self.assertRaises(bk.BackupError):
            bk.restore_database(self.rec, "other_db", overwrite_live=True)
        with self.assertRaises(bk.BackupError):
            bk.restore_database(self.rec, 'x"; DROP DATABASE y; --')
        self.rec.status = "created"
        with self.assertRaises(bk.BackupError):
            bk.restore_database(self.rec, "restore_check")

    def test_existing_target_database_is_refused(self):
        self.fake.db_exists = True
        with self.assertRaises(bk.BackupError) as cm:
            bk.restore_database(self.rec, "restore_check")
        self.assertIn("already exists", str(cm.exception))
        self.assertFalse(any("CREATE DATABASE" in c[-1] for c in self.fake.calls))

    def test_overwrite_live_takes_a_safety_backup_first(self):
        before = BackupRecord.objects.filter(kind="db", status="verified").count()
        out = bk.restore_database(self.rec, self.live, overwrite_live=True)
        self.assertEqual(BackupRecord.objects.filter(kind="db", status="verified").count(), before + 1)
        self.assertIsNotNone(out["safety_backup_id"])
        tools = self.fake.tools()
        restore_idx = max(i for i, c in enumerate(self.fake.calls)
                          if tools[i] == "pg_restore" and "--list" not in c)
        last_dump = max(i for i, t in enumerate(tools) if t == "pg_dump")
        self.assertLess(last_dump, restore_idx)
        self.assertIn("--clean", self.fake.calls[restore_idx])

    def test_failed_safety_backup_aborts_the_overwrite(self):
        self.fake.dump_rc = 1
        with self.assertRaises(bk.BackupError):
            bk.restore_database(self.rec, self.live, overwrite_live=True)
        self.assertFalse(any("--clean" in c for c in self.fake.calls))

    def test_tampered_backup_is_refused_at_restore(self):
        with open(self.rec.path, "ab") as fh:
            fh.write(b"x")
        with self.assertRaises(bk.BackupError):
            bk.restore_database(self.rec, "restore_check")
        self.assertFalse(any("CREATE DATABASE" in c[-1] for c in self.fake.calls))


class RetentionTests(BackupBase):
    def ticks(self, epochs):
        Tick.objects.bulk_create([Tick(symbol="frxEURUSD", epoch=e, bid=Decimal("1.1"),
                                       ask=Decimal("1.1001"), quote=Decimal("1.10005"))
                                  for e in epochs])

    def test_tick_pruning_dry_run_then_apply(self):
        old, new = int(NOW.timestamp()) - 100 * 86400, int(NOW.timestamp()) - 86400
        self.ticks([old, old + 1, new])
        r = prune_ticks(60, False, NOW)
        self.assertEqual((r["matched"], r["deleted"], Tick.objects.count()), (2, 0, 3))
        r = prune_ticks(60, True, NOW)
        self.assertEqual((r["deleted"], list(Tick.objects.values_list("epoch", flat=True))), (2, [new]))

    def test_minimum_retention_is_enforced(self):
        with self.assertRaises(RetentionError):
            prune_all(days={"ticks": 3})
        with self.assertRaises(RetentionError):
            prune_all(days={"state_transitions": 5})

    def test_transitions_are_archived_and_verified_before_deletion(self):
        for i in range(3):
            StateTransition.objects.create(from_state="A", to_state="B", reason=f"old{i}")
        StateTransition.objects.create(from_state="B", to_state="C", reason="recent")
        old_ids = list(StateTransition.objects.filter(reason__startswith="old").values_list("pk", flat=True))
        StateTransition.objects.filter(pk__in=old_ids).update(created_at=NOW - timedelta(days=200))
        qs = StateTransition.objects.filter(created_at__lt=NOW - timedelta(days=90))
        fields = ["id", "from_state", "to_state", "reason", "created_at"]

        dry = archive_then_delete(qs, "state_transitions", fields, False, NOW)
        self.assertEqual((dry["matched"], dry["deleted"], dry["file"]), (3, 0, None))
        self.assertEqual(StateTransition.objects.count(), 4)

        out = archive_then_delete(qs, "state_transitions", fields, True, NOW)
        self.assertEqual((out["archived"], out["deleted"]), (3, 3))
        self.assertEqual(list(StateTransition.objects.values_list("reason", flat=True)), ["recent"])
        path = Path(self.tmp / "a" / out["file"])
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh]
        self.assertEqual(sorted(r["reason"] for r in rows), ["old0", "old1", "old2"])
        self.assertEqual({r["id"] for r in rows}, set(old_ids))
        sidecar = path.with_name(path.name + ".sha256").read_text()
        self.assertEqual(sidecar.split()[0], bk.file_sha(path))

    def test_prune_all_applies_every_rule_and_audits(self):
        EngineEvent.objects.create(engine="x")
        EngineEvent.objects.update(created_at=NOW - timedelta(days=30))
        ScanRecord.objects.create(symbol="frxEURUSD", timeframe="M15", status="candidate", payload={})
        ScanRecord.objects.update(created_at=NOW - timedelta(days=60))
        report = prune_all(apply=True, now=NOW)
        self.assertEqual((report["engine_events"]["deleted"], report["scan_records"]["deleted"]), (1, 1))
        self.assertEqual((EngineEvent.objects.count(), ScanRecord.objects.count()), (0, 0))
        self.assertTrue(AuditLog.objects.filter(action="data_pruned").exists())
        self.assertEqual(prune_all(apply=True, now=NOW)["ticks"]["deleted"], 0)


from decimal import Decimal  # noqa: E402


class HealthRuleTests(SimpleTestCase):
    def test_worst(self):
        self.assertEqual(worst(["ok", "warning", "ok"]), "warning")
        self.assertEqual(worst(["warning", "critical"]), "critical")
        self.assertEqual(worst([]), "ok")

    def test_freshness(self):
        self.assertEqual(freshness_level(10, False, 30, 300), "ok")
        self.assertEqual(freshness_level(100, False, 30, 300), "warning")
        self.assertEqual(freshness_level(1000, False, 30, 300), "critical")
        self.assertEqual(freshness_level(None, False, 30, 300), "critical")
        self.assertEqual(freshness_level(99999, True, 30, 300), "ok")   # market closed
        self.assertEqual(freshness_level(None, True, 30, 300), "warning")

    def test_disk_and_backup_levels(self):
        self.assertEqual(disk_level(50 * GB, 100 * GB), "ok")
        self.assertEqual(disk_level(4 * GB, 100 * GB), "warning")
        self.assertEqual(disk_level(0.5 * GB, 100 * GB), "critical")
        self.assertEqual(disk_level(9 * GB, 200 * GB), "warning")   # under 10 percent
        self.assertEqual(backup_level(5, False), "ok")
        self.assertEqual(backup_level(40, False), "warning")
        self.assertEqual(backup_level(5, True), "warning")
        self.assertEqual(backup_level(200, False), "critical")
        self.assertEqual(backup_level(None, False), "warning")

    def hb(self, age, state="operational", detail="fine"):
        return SimpleNamespace(state=state, detail=detail,
                               last_heartbeat=NOW - timedelta(seconds=age))

    def test_running_services_are_ok(self):
        r = service_check(SPEC["central_ai"], self.hb(5), NOW, False, 0)
        self.assertEqual(r["status"], "ok")

    def test_never_started_required_vs_optional(self):
        self.assertEqual(service_check(SPEC["central_ai"], None, NOW, False, 0)["status"], "warning")
        r = service_check(SPEC["forecaster"], None, NOW, False, 0)
        self.assertEqual((r["status"], r["detail"]), ("ok", "Optional, not started."))

    def test_stale_and_degraded(self):
        self.assertEqual(service_check(SPEC["central_ai"], self.hb(120), NOW, False, 0)["status"], "warning")
        self.assertEqual(service_check(SPEC["forecaster"], self.hb(120), NOW, False, 0)["status"], "warning")
        r = service_check(SPEC["candle_builder"], self.hb(3, "degraded", "boom"), NOW, False, 0)
        self.assertEqual(r["status"], "warning")
        self.assertIn("boom", r["detail"])
        self.assertEqual(service_check(SPEC["forecaster"], self.hb(3, "pending", "no model"), NOW, False, 0)["status"], "ok")

    def test_collector_is_quiet_when_the_market_is_closed(self):
        r = service_check(SPEC["market_data"], self.hb(100000), NOW, True, 0)
        self.assertEqual(r["status"], "ok")
        self.assertEqual(service_check(SPEC["market_data"], self.hb(100000), NOW, False, 0)["status"], "warning")

    def test_open_positions_without_a_working_monitor_are_critical(self):
        spec = SPEC["execution_monitor"]
        self.assertEqual(service_check(spec, None, NOW, False, 0)["status"], "warning")
        r = service_check(spec, None, NOW, False, 2)
        self.assertEqual(r["status"], "critical")
        self.assertIn("2 open position", r["detail"])
        self.assertEqual(service_check(spec, self.hb(120), NOW, False, 1)["status"], "critical")
        self.assertEqual(service_check(spec, self.hb(3, "degraded", "no fresh price"), NOW, False, 1)["status"], "critical")
        self.assertEqual(service_check(spec, self.hb(3), NOW, False, 1)["status"], "ok")


class RunHealthTests(TestCase):
    def run_it(self, now):
        with patch("core.health.check_redis", return_value={"level": "ok", "detail": "fine"}):
            return run_health(now)

    def test_structure_and_database_check(self):
        d = self.run_it(NOW)
        self.assertIn(d["overall"], ("ok", "warning", "critical"))
        self.assertEqual({c["group"] for c in d["checks"]},
                         {"Infrastructure", "Data", "Services", "Backups", "Safety"})
        db = next(c for c in d["checks"] if c["name"] == "PostgreSQL")
        self.assertEqual(db["status"], "ok")
        self.assertTrue(all({"group", "name", "status", "detail"} <= set(c) for c in d["checks"]))
        self.assertGreater(d["info"]["db_size_bytes"], 0)

    def test_open_market_without_data_is_critical_and_no_backup_is_a_warning(self):
        d = self.run_it(NOW)
        tick = next(c for c in d["checks"] if c["name"] == "Latest tick")
        self.assertEqual(tick["status"], "critical")
        self.assertEqual(d["overall"], "critical")
        backup = next(c for c in d["checks"] if c["name"] == "Database backup")
        self.assertEqual(backup["status"], "warning")

    def test_closed_market_does_not_alarm_missing_ticks(self):
        saturday = datetime(2026, 12, 19, 12, 0, tzinfo=tz.utc)
        d = self.run_it(saturday)
        tick = next(c for c in d["checks"] if c["name"] == "Latest tick")
        self.assertEqual(tick["status"], "warning")  # no data at all, but not critical
        self.assertTrue(d["market_closed"])

    def test_verified_backup_and_emergency_stop_are_reflected(self):
        BackupRecord.objects.create(kind="db", path="/x/y.dump", status="verified")
        ctrl = SystemControl.get()
        ctrl.emergency_stop = True
        ctrl.save()
        d = self.run_it(timezone.now())
        backup = next(c for c in d["checks"] if c["name"] == "Database backup")
        self.assertEqual(backup["status"], "ok")
        stop = next(c for c in d["checks"] if c["name"] == "Emergency stop")
        self.assertEqual(stop["status"], "warning")

    def test_a_later_failed_backup_is_flagged(self):
        BackupRecord.objects.create(kind="db", path="/x/a", status="verified")
        BackupRecord.objects.create(kind="db", path="/x/b", status="failed", detail="disk full")
        d = self.run_it(timezone.now())
        backup = next(c for c in d["checks"] if c["name"] == "Database backup")
        self.assertEqual(backup["status"], "warning")
        self.assertIn("disk full", backup["detail"])

    def test_api_requires_login(self):
        self.assertIn(self.client.get("/api/health/").status_code, (401, 403))
        self.assertEqual(self.client.get("/health/").status_code, 302)
        self.client.force_login(User.objects.create_user("own", password="x", role="owner"))
        with patch("core.health.check_redis", return_value={"level": "ok", "detail": "fine"}):
            d = self.client.get("/api/health/").json()
        self.assertIn("overall", d)
        self.assertEqual(self.client.get("/health/").status_code, 200)


class LoggingTests(SimpleTestCase):
    def test_json_lines_with_redaction_and_exceptions(self):
        rec = logging.LogRecord("sintra.test", logging.INFO, "f", 1, "hello %s", ("world",), None)
        rec.fields = {"ok": 1, "api_key": "SECRET", "nested": {"Password": "p", "n": 2}}
        out = json.loads(JsonFormatter().format(rec))
        self.assertEqual((out["message"], out["level"], out["logger"]), ("hello world", "INFO", "sintra.test"))
        self.assertEqual(out["fields"]["ok"], 1)
        self.assertEqual(out["fields"]["api_key"], "[redacted]")
        self.assertEqual(out["fields"]["nested"], {"Password": "[redacted]", "n": 2})
        try:
            raise ValueError("bad")
        except ValueError:
            import sys
            rec = logging.LogRecord("sintra.test", logging.ERROR, "f", 1, "failed", (), sys.exc_info())
        self.assertIn("ValueError: bad", json.loads(JsonFormatter().format(rec))["exception"])


class RateLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.owner = User.objects.create_user("own", password="x", role="owner")

    def post(self, url, body=None):
        return self.client.post(url, body or {}, content_type="application/json").status_code

    def test_control_scope_limits_orders(self):
        self.client.force_login(self.owner)
        with patch.dict(ControlThrottle.THROTTLE_RATES, {"control": "2/min"}):
            codes = [self.post("/api/paper/order/", {"side": "buy", "volume": "0.1"}) for _ in range(3)]
        self.assertNotIn(429, codes[:2])
        self.assertEqual(codes[2], 429)

    def test_emergency_stop_is_never_rate_limited(self):
        self.client.force_login(self.owner)
        with patch.dict(ControlThrottle.THROTTLE_RATES, {"control": "1/min"}):
            codes = [self.post("/api/emergency-stop/", {"active": False}) for _ in range(4)]
        self.assertEqual(codes, [200, 200, 200, 200])

    @override_settings(LOGIN_RATE_LIMIT=3)
    def test_login_attempts_are_limited_per_ip(self):
        codes = [self.client.post("/admin/login/", {"username": "x", "password": "y"}).status_code
                 for _ in range(5)]
        self.assertEqual(codes[:3], [200, 200, 200])
        self.assertEqual(codes[3:], [429, 429])
        self.assertEqual(self.client.get("/admin/login/").status_code, 200)  # viewing is not limited