import tempfile
from datetime import datetime, timedelta, timezone as tz
from decimal import Decimal
from io import StringIO
from pathlib import Path

import numpy as np
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from accounts.models import AuditLog

from .builder import aggregate
from .historical import (FAR_FUTURE, best_shift, closed_share, derive, overlap_stats,
                         parse_lines, to_m1, verify)
from .models import Candle


def ep(y, m, d, h=0, mi=0):
    return int(datetime(y, m, d, h, mi, tzinfo=tz.utc).timestamp())


class ParseTests(SimpleTestCase):
    def test_histdata_style_with_a_fixed_offset(self):
        r = parse_lines(["20240102 170000;1.10400;1.10410;1.10390;1.10405;0"], -5)
        self.assertEqual(r["rows"], [(ep(2024, 1, 2, 22), 1.104, 1.1041, 1.1039, 1.10405)])

    def test_dukascopy_style_and_header(self):
        r = parse_lines(["Gmt time,Open,High,Low,Close,Volume",
                         "02.01.2024 22:00:00.000,1.1040,1.1041,1.1039,1.10405,120.5"], 0)
        self.assertEqual((len(r["rows"]), r["stats"]["header"]), (1, 1))
        self.assertEqual(r["rows"][0][0], ep(2024, 1, 2, 22))

    def test_separate_date_and_time_columns(self):
        r = parse_lines(["2024.01.02,22:00,1.1040,1.1041,1.1039,1.10405,120"], 0)
        self.assertEqual(r["rows"][0][0], ep(2024, 1, 2, 22))

    def test_quality_counts(self):
        r = parse_lines([
            "20240102 170000;1.1040;1.1041;1.1039;1.1040;0",
            "20240102 170000;1.1040;1.1041;1.1039;1.1040;0",   # duplicate
            "20240102 170100;1.1040;1.1030;1.1039;1.1040;0",   # high below open
            "20240102 170230;1.1040;1.1041;1.1039;1.1040;0",   # not minute aligned
            "hello;world",
            "20240102 170300;1.1040;1.1045;1.1039;1.1044;0",
            "", ], 0)
        s = r["stats"]
        self.assertEqual((len(r["rows"]), s["duplicates"], s["bad_ohlc"], s["not_minute_aligned"],
                          s["unparseable"], s["blank"]), (2, 1, 1, 1, 1, 1))
        self.assertEqual(s["samples"], ["hello;world"])

    def test_date_range_filter(self):
        lines = [f"20240102 {h:02d}0000;1.1;1.1;1.1;1.1;0" for h in (9, 10, 11)]
        r = parse_lines(lines, 0, start_epoch=ep(2024, 1, 2, 10), end_epoch=ep(2024, 1, 2, 10, 59))
        self.assertEqual((len(r["rows"]), r["stats"]["outside_range"]), (1, 2))


class ClosedShareTests(SimpleTestCase):
    def test_window_edges(self):
        sat, wed = ep(2026, 12, 19, 12), ep(2026, 12, 23, 12)
        self.assertEqual(closed_share([sat]), 1.0)
        self.assertEqual(closed_share([wed]), 0.0)
        self.assertEqual(closed_share([ep(2026, 12, 25, 22, 30)]), 0.0)   # Friday evening, winter hours
        self.assertEqual(closed_share([ep(2026, 12, 25, 23, 30)]), 1.0)
        self.assertEqual(closed_share([ep(2026, 12, 20, 19, 30)]), 1.0)
        self.assertEqual(closed_share([ep(2026, 12, 20, 20, 30)]), 0.0)   # Sunday open
        self.assertEqual(closed_share([]), 0.0)


class AggregateShareTests(SimpleTestCase):
    def five(self, skip=()):
        base = 1_800_000_000 - 1_800_000_000 % 300
        return [{"open_time": base + 60 * i, "open": 1 + i, "high": 2 + i, "low": i, "close": 1.5 + i}
                for i in range(5) if i not in skip], base

    def test_strict_default_and_relaxed_import(self):
        rows, base = self.five(skip={2})
        self.assertEqual(aggregate(rows, 300, base + 1000), [])
        out = aggregate(rows, 300, base + 1000, min_share=0.8)
        self.assertEqual((out[0]["open"], out[0]["close"], out[0]["high"], out[0]["low"]), (1, 5.5, 6, 0))
        rows, base = self.five(skip={1, 2})  # 3 of 5 is below 80%
        self.assertEqual(aggregate(rows, 300, base + 1000, min_share=0.8), [])


def walk(n, seed=0, step=0.0003, start=1.1):
    rng = np.random.default_rng(seed)
    out, price = [], start
    for i in range(n):
        out.append(price)
        price += rng.normal(0, step)
    return out


class OverlapTests(SimpleTestCase):
    def test_stats_and_minimum_overlap(self):
        stored = {3600 * i: p for i, p in enumerate(walk(80))}
        same = dict(stored)
        self.assertEqual(overlap_stats(same, stored)["median"], 0.0)
        off = {t: p + 0.00003 for t, p in stored.items()}
        self.assertAlmostEqual(overlap_stats(off, stored)["median"], 0.3, places=6)
        self.assertIsNone(overlap_stats({t: p for t, p in list(same.items())[:20]}, stored))

    def test_best_shift_finds_a_three_hour_error(self):
        stored = {3600 * i: p for i, p in enumerate(walk(200, seed=3))}
        file_close = {t - 3 * 3600: p for t, p in stored.items()}  # file times are 3h too early
        k, res = best_shift(file_close, stored)
        self.assertEqual(k, 3)
        v = verify(file_close, stored, 0.0, tz_offset_hours=0.0)
        self.assertFalse(v["verified"])
        self.assertIn("--tz-offset-hours -3", v["problems"][0])

    def test_verify_outcomes(self):
        stored = {3600 * i: p for i, p in enumerate(walk(100, seed=4))}
        self.assertTrue(verify(dict(stored), stored, 0.0)["verified"])
        none = verify({10 ** 9 + 3600 * i: 1.1 for i in range(100)}, stored, 0.0)
        self.assertEqual((none["verified"], none["problems"], none["overlap"]), (False, [], None))
        weekend = verify(dict(stored), stored, 0.02)
        self.assertEqual(len(weekend["problems"]), 1)
        self.assertIn("weekend", weekend["problems"][0])


def make_m1(start, hours, seed=1):
    rng = np.random.default_rng(seed)
    rows, price = [], 1.1
    for i in range(hours * 60):
        o, c = price, price + rng.normal(0, 0.0003)
        h = max(o, c) + abs(rng.normal(0, 0.0001))
        l = min(o, c) - abs(rng.normal(0, 0.0001))
        rows.append((start + 60 * i, round(o, 5), round(h, 5), round(l, 5), round(c, 5)))
        price = c
    return rows


MON = ep(2026, 1, 5)  # a Monday


class ImportCommandTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.rows = make_m1(MON, 96)  # Monday to Thursday, no weekend rows
        self.path = Path(tmp.name) / "m1.csv"
        self.path.write_text("\n".join(
            f"{datetime.fromtimestamp(t - 5 * 3600, tz.utc):%Y%m%d %H%M%S};{o:.5f};{h:.5f};{l:.5f};{c:.5f};0"
            for t, o, h, l, c in self.rows))

    def store_h1(self):
        Candle.objects.bulk_create([
            Candle(symbol="frxEURUSD", timeframe="H1", open_time=c["open_time"],
                   open=Decimal(f"{c['open']:.5f}"), high=Decimal(f"{c['high']:.5f}"),
                   low=Decimal(f"{c['low']:.5f}"), close=Decimal(f"{c['close']:.5f}"), source="t")
            for c in derive(to_m1(self.rows))["H1"]])

    def run_cmd(self, *extra, offset="-5"):
        out = StringIO()
        call_command("import_candles", str(self.path), "--source", "test",
                     "--tz-offset-hours", offset, *extra, stdout=out)
        return out.getvalue()

    def test_dry_run_writes_nothing(self):
        self.store_h1()
        out = self.run_cmd()
        self.assertIn("Dry run", out)
        self.assertIn("median close difference 0.00 pips", out)
        self.assertEqual(Candle.objects.count(), 96)

    def test_apply_adds_only_missing_candles_and_never_overwrites(self):
        self.store_h1()
        self.run_cmd("--apply")
        by = lambda tf: Candle.objects.filter(timeframe=tf, source="import:test").count()
        self.assertEqual((by("M5"), by("M15"), by("M30"), by("H4"), by("D1")), (1152, 384, 192, 24, 4))
        self.assertEqual(by("H1"), 0)
        self.assertEqual(Candle.objects.filter(timeframe="H1", source="t").count(), 96)
        self.assertEqual(by("M1"), 0)
        self.assertTrue(AuditLog.objects.filter(action="historical_import").exists())
        self.run_cmd("--apply")  # idempotent
        self.assertEqual(by("M15"), 384)

    def test_with_m1(self):
        self.store_h1()
        self.run_cmd("--apply", "--with-m1")
        self.assertEqual(Candle.objects.filter(timeframe="M1", source="import:test").count(), 5760)

    def test_wrong_offset_is_refused_with_the_right_hint(self):
        self.store_h1()
        before = Candle.objects.count()
        with self.assertRaises(CommandError) as cm:
            self.run_cmd("--apply", offset="0")
        self.assertIn("--tz-offset-hours -5", str(cm.exception))
        self.assertEqual(Candle.objects.count(), before)

    def test_no_overlap_needs_explicit_acceptance(self):
        with self.assertRaises(CommandError) as cm:
            self.run_cmd("--apply")
        self.assertIn("cannot be verified", str(cm.exception))
        self.assertEqual(Candle.objects.count(), 0)
        self.run_cmd("--apply", "--accept-unverified")
        self.assertEqual(Candle.objects.filter(timeframe="H1", source="import:test").count(), 96)

    def test_bad_inputs(self):
        with self.assertRaises(CommandError):
            call_command("import_candles", str(self.path), "--source", "Bad Name!")
        with self.assertRaises(CommandError):
            call_command("import_candles", "/nonexistent.csv", "--source", "x")
        junk = self.path.with_name("junk.csv")
        junk.write_text("\n".join(["a;b", "c;d", "e;f"] * 5))
        with self.assertRaises(CommandError):
            call_command("import_candles", str(junk), "--source", "x")