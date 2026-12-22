import hashlib
import tempfile
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
from django.test import SimpleTestCase, TestCase, override_settings

from accounts.models import User
from intelligence import indicators as ind
from market_data.models import Candle

from .features import FEATURE_COLUMNS
from .forecasting import ForecastError, evaluate_ohlc_pending, make_ohlc_forecast
from .models import DatasetVersion, ExperimentRun, OhlcForecast, OhlcHorizonResult
from .ohlc import (build_horizons, build_ohlc_dataset, build_targets, fit_final, run_ohlc,
                   score_horizon, to_prices)
from .pipeline import build_ohlc_dataset_version, run_ohlc_experiment
from .registry import OHLC_ALGO, RegistryError, register_ohlc_version, transition, validation_checks
from .splits import walk_forward_splits
from .tests import NOW, STEP_S, store_candles, synth
from .truth import ohlc_overlay_data, ohlc_recent, ohlc_summary


def planted_ohlc(n=900, nh=3, seed=0, signal=True):
    rng = np.random.default_rng(seed)
    X = pd.DataFrame(rng.normal(size=(n, len(FEATURE_COLUMNS))), columns=FEATURE_COLUMNS)
    X["adx_14"] = rng.uniform(5, 45, n)
    scale = np.exp(0.7 * X["atr_pct"].to_numpy()) if signal else np.ones(n)
    prev = np.zeros(n)
    for h in range(1, nh + 1):
        c = scale * rng.normal(size=n) * 0.5 * np.sqrt(h)
        X[f"y_close_{h}"] = c
        X[f"y_open_{h}"] = prev
        X[f"y_high_{h}"] = np.maximum(c, prev) + scale * np.abs(rng.normal(size=n)) * 0.3
        X[f"y_low_{h}"] = np.minimum(c, prev) - scale * np.abs(rng.normal(size=n)) * 0.3
        prev = c
    X.insert(0, "pos", np.arange(n))
    X.insert(1, "open_time", 1_700_000_100 + np.arange(n) * 900)
    return X


def ramp_df(n=60, gap_at=None):
    close = 1 + 0.001 * np.arange(n)
    t = 1_700_000_100 + np.arange(n) * 900
    if gap_at:
        t = t.copy()
        t[gap_at:] += 10 * 900
    return pd.DataFrame({"open": close - 0.0001, "high": close + 0.0005,
                         "low": close - 0.0005, "close": close, "open_time": t})


class TargetTests(SimpleTestCase):
    def test_target_values_and_gap_flag(self):
        df = ramp_df()
        tg = build_targets(df, 900, horizons=3)
        atr = ind.atr(df).to_numpy()
        i = 30
        c, o, hi = df["close"].to_numpy(), df["open"].to_numpy(), df["high"].to_numpy()
        self.assertAlmostEqual(tg["y_close_2"].iloc[i], (c[i + 2] - c[i]) / atr[i])
        self.assertAlmostEqual(tg["y_open_2"].iloc[i], (o[i + 2] - c[i]) / atr[i])
        self.assertAlmostEqual(tg["y_high_1"].iloc[i], (hi[i + 1] - c[i]) / atr[i])
        self.assertTrue(tg["targets_ok"].iloc[20])
        self.assertFalse(tg["targets_ok"].iloc[-1])
        gapped = build_targets(ramp_df(gap_at=40), 900, horizons=3)["targets_ok"]
        self.assertTrue(gapped.iloc[20])
        self.assertFalse(gapped.iloc[38])

    def test_dataset_rows_match_the_candles(self):
        df = synth(700)
        ds, rep = build_ohlc_dataset(df, "M15", horizons=2)
        self.assertEqual(rep["rows_out"], len(ds))
        self.assertGreater(len(ds), 500)
        self.assertFalse(ds.isna().any().any())
        p = int(ds["pos"].iloc[0])
        atr = ind.atr(df).to_numpy()
        self.assertAlmostEqual(ds["y_close_2"].iloc[0],
                               (df["close"].iloc[p + 2] - df["close"].iloc[p]) / atr[p])


class HarnessTests(SimpleTestCase):
    def go(self, signal):
        ds = planted_ohlc(signal=signal)
        folds = walk_forward_splits(np.arange(len(ds)), 400, 100, horizon=3)
        return run_ohlc(ds, folds)

    def test_finds_planted_interval_width_signal(self):
        r = self.go(True)
        self.assertGreater(r["skill"]["overall"], 0.05)
        self.assertGreaterEqual(r["folds_won"], 4)
        self.assertEqual((r["horizons"], r["folds"]), (3, 5))
        self.assertIn("coverage_80", r["models"]["model"]["per"]["close"]["1"])

    def test_noise_shows_no_skill_and_calibrated_intervals(self):
        r = self.go(False)
        self.assertLess(r["skill"]["overall"], 0.05)
        self.assertGreater(r["models"]["model"]["mean_coverage_80"], 0.65)
        self.assertLess(r["models"]["model"]["mean_coverage_80"], 0.92)
        self.assertEqual(r["direction"]["1"]["n"] > 0, True)


class ForecastShapeTests(SimpleTestCase):
    def test_horizons_are_ordered_chained_and_converted(self):
        ds = planted_ohlc(600)
        bundle = fit_final(ds)
        x = ds[FEATURE_COLUMNS].iloc[0].to_numpy(dtype=float)
        hz = build_horizons(bundle, x, 12)
        self.assertEqual(len(hz), 3)
        self.assertEqual(hz[0]["open"], 0.0)
        self.assertEqual(hz[1]["open"], hz[0]["close"][1])
        for r in hz:
            for t in ("close", "high", "low"):
                self.assertEqual(r[t], sorted(r[t]))

    def test_candle_is_made_coherent_and_flagged(self):
        row = {"h": 1, "open": 0.0, "close": [-0.2, 0.1, 0.4], "high": [0.0, 0.05, 0.6],
               "low": [-0.5, -0.3, -0.1]}
        p = to_prices(1.1, 0.001, [row])[0]
        self.assertAlmostEqual(p["high"], 1.1001)       # lifted to the body top
        self.assertAlmostEqual(p["low"], 1.0997)
        self.assertTrue(p["adjusted"])
        self.assertEqual(p["direction"], "up")
        self.assertAlmostEqual(p["high_band"][1], 1.1006)  # intervals are never adjusted

    def test_horizon_scoring_known_values(self):
        row = {"h": 1, "open": 0.0, "close": [-0.5, 0.0, 0.5], "high": [0.0, 0.5, 1.0],
               "low": [-1.0, -0.5, 0.0], "b_close": [-1, 0, 1], "b_high": [0, 0.5, 1.5],
               "b_low": [-1.5, -0.5, 0]}
        candle = {"open": 1.1000, "high": 1.1006, "low": 1.0995, "close": 1.1002}
        d = score_horizon(1.1, 0.001, row, candle)
        self.assertEqual(d["inside"], {"close": True, "high": True, "low": True})
        self.assertAlmostEqual(d["pinball"]["close"][0], (0.07 + 0.1 + 0.03) / 3, places=6)
        self.assertIsNone(d["direction_correct"])       # median 0 makes no direction call
        self.assertAlmostEqual(d["error_close_pips"], 2.0, places=6)
        self.assertAlmostEqual(d["open_error_pips"], 0.0, places=6)


def ohlc_dv(tmp, nh=3, n=600, name="o1"):
    ds = planted_ohlc(n, nh)
    path = Path(tmp) / f"{name}.csv"
    ds.to_csv(path, index=False)
    return DatasetVersion.objects.create(
        name=name, symbol="frxEURUSD", timeframe="M15", horizon=nh, k=0.0, rows=n,
        first_time=int(ds["open_time"].iloc[0]), last_time=int(ds["open_time"].iloc[-1]),
        class_counts={}, validation={}, build_report={"kind": "ohlc"}, fold_count=3,
        content_hash=hashlib.sha256(path.read_bytes()).hexdigest(), file_path=str(path))


def ohlc_run(dv, good=True, recent=0, kind="ohlc"):
    s = {"overall": 0.06 if good else 0.0, "close": 0.01 if good else 0.0,
         "high": 0.1, "low": 0.08}
    res = {"kind": "ohlc", "horizons": dv.horizon, "test_rows": 3000 if good else 500,
           "folds": 5, "folds_won": 5 if good else 2,
           "best_baseline": "hour_of_day_quantiles", "skill": s,
           "models": {"model": {"mean_pinball": 0.2, "mean_coverage_80": 0.79}}}
    cfg = {"seed": 7, "dataset_hash": dv.content_hash, "recent_rows": recent}
    if kind:
        cfg["kind"] = kind
    return ExperimentRun.objects.create(dataset=dv, config=cfg, results=res)


class Base(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ov = override_settings(MODELS_DIR=Path(tmp.name) / "m", DATASETS_DIR=Path(tmp.name))
        ov.enable()
        self.addCleanup(ov.disable)
        self.tmp = tmp.name
        self.owner = User.objects.create_user("own", password="x", role="owner")


class RegistryTests(Base):
    def test_register_validate_and_promote(self):
        dv = ohlc_dv(self.tmp)
        mv = register_ohlc_version(dv, ohlc_run(dv))
        self.assertEqual((mv.algorithm, mv.stage, mv.name),
                         (OHLC_ALGO, "experimental", "frxEURUSD_M15_ohlc_h3"))
        self.assertTrue(all(c["passed"] for c in validation_checks(mv)),
                        [c for c in validation_checks(mv) if not c["passed"]])
        for s in ("validated", "approved", "production"):
            transition(mv.pk, s, self.owner, "ok")

    def test_weak_evidence_cannot_validate(self):
        dv = ohlc_dv(self.tmp)
        mv = register_ohlc_version(dv, ohlc_run(dv, good=False))
        with self.assertRaises(RegistryError) as cm:
            transition(mv.pk, "validated", self.owner, "try")
        self.assertIn("out-of-sample rows", str(cm.exception))
        self.assertIn("skill", str(cm.exception))

    def test_non_ohlc_run_is_refused_and_recent_rows_are_respected(self):
        dv = ohlc_dv(self.tmp)
        with self.assertRaises(RegistryError):
            register_ohlc_version(dv, ohlc_run(dv, kind=None))
        self.assertEqual(register_ohlc_version(dv, ohlc_run(dv, recent=300)).fit_rows, 300)


class OhlcForecastTests(Base):
    def setUp(self):
        super().setUp()
        self.dv = ohlc_dv(self.tmp)
        self.mv = register_ohlc_version(self.dv, ohlc_run(self.dv))
        store_candles(synth(400))

    def test_research_flag_labels_and_immutability(self):
        with self.assertRaises(ForecastError):
            make_ohlc_forecast(self.mv, NOW)
        f = make_ohlc_forecast(self.mv, NOW, allow_research=True)
        self.assertEqual((f.mode, f.horizon, len(f.horizons)), ("research", 3, 3))
        self.assertIsNone(make_ohlc_forecast(self.mv, NOW, allow_research=True))
        f.horizon = 9
        with self.assertRaises(RuntimeError):
            f.save()
        with self.assertRaises(RuntimeError):
            f.delete()

    def test_refuses_stale_data(self):
        with self.assertRaises(ForecastError) as cm:
            make_ohlc_forecast(self.mv, NOW + 10_000, allow_research=True)
        self.assertIn("stale", str(cm.exception))

    def test_overlay_and_recent_views(self):
        f = make_ohlc_forecast(self.mv, NOW, allow_research=True)
        o = ohlc_overlay_data("frxEURUSD", "M15", NOW)
        self.assertTrue(o["available"])
        self.assertEqual((len(o["points"]), o["points"][0]["time"], o["points"][1]["time"]),
                         (4, f.base_time, f.base_time + 900))
        self.assertFalse(ohlc_overlay_data("frxEURUSD", "M15", NOW + 10_000)["available"])
        self.assertFalse(ohlc_overlay_data("frxEURUSD", "H1", NOW)["available"])
        rec = ohlc_recent("frxEURUSD")
        self.assertEqual((len(rec), len(rec[0]["rows"]), rec[0]["rows"][0]["status"]), (1, 3, "pending"))


BASE = 1_000_000


def hrow(h):
    return {"h": h, "open": 0.0, "close": [-0.5, 0.0, 0.5], "high": [0.0, 0.5, 1.0],
            "low": [-1.0, -0.5, 0.0], "b_close": [-1, 0, 1], "b_high": [0, 0.5, 1.5],
            "b_low": [-1.5, -0.5, 0]}


def manual(mv):
    return OhlcForecast.objects.create(
        model_version=mv, mode="research", stage_at_forecast="experimental",
        symbol="frxEURUSD", timeframe="M15", horizon=3, base_time=BASE, base_close=1.1,
        atr_base=0.001, adx_base=30.0, horizons=[hrow(1), hrow(2), hrow(3)])


def put(specs):
    """specs: (offset in candles, open, high, low, close)"""
    Candle.objects.bulk_create([
        Candle(symbol="frxEURUSD", timeframe="M15", open_time=BASE + 900 * off,
               open=Decimal(str(o)), high=Decimal(str(h)), low=Decimal(str(l)),
               close=Decimal(str(c)), source="t") for off, o, h, l, c in specs])


class EvaluationTests(Base):
    def setUp(self):
        super().setUp()
        dv = ohlc_dv(self.tmp)
        self.mv = register_ohlc_version(dv, ohlc_run(dv))

    def test_each_horizon_is_evaluated_independently_and_once(self):
        f = manual(self.mv)
        put([(1, 1.1000, 1.1006, 1.0995, 1.1002), (2, 1.1002, 1.1010, 1.1000, 1.1008)])
        self.assertEqual(evaluate_ohlc_pending(BASE + 2 * 900 + 60),
                         {"evaluated": 2, "void": 0, "pending": 1})
        r = {x.h: x for x in OhlcHorizonResult.objects.filter(forecast=f)}
        self.assertEqual(r[1].detail["inside"]["close"], True)
        self.assertEqual(r[2].detail["inside"]["close"], False)   # close z = 0.8 > 0.5
        put([(3, 1.1008, 1.1012, 1.1005, 1.1010)])
        self.assertEqual(evaluate_ohlc_pending(BASE + 3 * 900 + 60)["evaluated"], 1)
        self.assertEqual(evaluate_ohlc_pending(BASE + 9999)["evaluated"], 0)
        self.assertEqual(OhlcHorizonResult.objects.count(), 3)
        res = OhlcHorizonResult.objects.first()
        res.status = "void"
        with self.assertRaises(RuntimeError):
            res.save()

    def test_gap_voids_only_the_affected_horizons(self):
        f = manual(self.mv)
        put([(1, 1.1, 1.1005, 1.0995, 1.1), (9, 1.1, 1.1005, 1.0995, 1.1),
             (10, 1.1, 1.1005, 1.0995, 1.1)])
        evaluate_ohlc_pending(BASE + 20 * 900)
        st = {x.h: x for x in OhlcHorizonResult.objects.filter(forecast=f)}
        self.assertEqual((st[1].status, st[2].status, st[3].status), ("evaluated", "void", "void"))
        self.assertIn("gap", st[2].reason.lower())

    def test_candles_that_never_arrive_become_void_not_wrong(self):
        f = manual(self.mv)
        put([(1, 1.1, 1.1005, 1.0995, 1.1)])
        evaluate_ohlc_pending(BASE + 30 * 900)
        st = {x.h: x for x in OhlcHorizonResult.objects.filter(forecast=f)}
        self.assertEqual((st[1].status, st[2].status, st[3].status), ("evaluated", "void", "void"))
        self.assertIn("Not enough later candles", st[3].reason)

    def test_summary_counts_and_withholds_a_verdict(self):
        manual(self.mv)
        put([(i, 1.1, 1.1006, 1.0995, 1.1002) for i in (1, 2, 3)])
        evaluate_ohlc_pending(BASE + 20 * 900)
        s = ohlc_summary("frxEURUSD")[0]
        self.assertEqual((s["forecasts"], s["evaluated"], s["void"], s["pending"]), (1, 3, 0, 0))
        self.assertEqual(s["by_horizon"][0]["n"], 1)
        self.assertFalse(s["enough_evidence"])
        self.assertEqual(s["overall"]["verdict"], "too_few_evaluated_forecasts")
        self.assertEqual(sum(b["count"] for b in s["overall"]["error_distribution"]), 3)


class PipelineTests(Base):
    def test_end_to_end_small_run(self):
        rng = np.random.default_rng(3)
        close = np.round(1.1 + np.cumsum(rng.normal(0, 0.0005, 800)), 5)
        open_ = np.r_[close[0], close[:-1]]
        high = np.round(np.maximum(open_, close) + np.abs(rng.normal(0, 0.0002, 800)), 5)
        low = np.round(np.minimum(open_, close) - np.abs(rng.normal(0, 0.0002, 800)), 5)
        Candle.objects.bulk_create([
            Candle(symbol="frxEURUSD", timeframe="M15", open_time=1_700_000_100 + 900 * i,
                   open=Decimal(f"{open_[i]:.5f}"), high=Decimal(f"{high[i]:.5f}"),
                   low=Decimal(f"{low[i]:.5f}"), close=Decimal(f"{close[i]:.5f}"), source="t")
            for i in range(800)])
        dv = build_ohlc_dataset_version("frxEURUSD", "M15", horizons=2)
        self.assertEqual((dv.horizon, dv.build_report["kind"]), (2, "ohlc"))
        run = run_ohlc_experiment(dv)
        self.assertEqual((run.config["kind"], run.results["horizons"]), ("ohlc", 2))
        self.assertIn("overall", run.results["skill"])
        mv = register_ohlc_version(dv, run)
        self.assertEqual(mv.stage, "experimental")
        self.assertTrue(any(not c["passed"] for c in validation_checks(mv)))  # tiny data cannot pass


class ApiTests(Base):
    def test_login_required_and_shapes(self):
        for u in ("summary", "recent", "overlay"):
            self.assertIn(self.client.get(f"/api/forecasts/ohlc/{u}/").status_code, (401, 403))
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get("/api/forecasts/ohlc/summary/").json(), [])
        self.assertEqual(self.client.get("/api/forecasts/ohlc/recent/").json(), [])
        self.assertFalse(self.client.get("/api/forecasts/ohlc/overlay/?timeframe=M15").json()["available"])
        self.assertEqual(self.client.get("/api/forecasts/ohlc/overlay/?timeframe=X9").status_code, 400)