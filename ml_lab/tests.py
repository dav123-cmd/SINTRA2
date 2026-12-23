from django.test import TestCase

# Create your tests here.
import numpy as np
import pandas as pd
from django.test import SimpleTestCase

from intelligence import indicators as ind

from .dataset import build_dataset, validate_candles
from .features import FEATURE_COLUMNS, build_features
from .labels import build_labels
from .splits import assert_no_overlap, walk_forward_splits

STEP = 900


def synth(n=600, seed=0):
    rng = np.random.default_rng(seed)
    close = 1.1 + np.cumsum(rng.normal(0, 0.0005, n))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + np.abs(rng.normal(0, 0.0002, n))
    low = np.minimum(open_, close) - np.abs(rng.normal(0, 0.0002, n))
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close,
                         "open_time": 1_700_000_100 + np.arange(n) * STEP})


def ramp(n=60, slope=0.001):
    close = 1 + slope * np.arange(n)
    return pd.DataFrame({"open": close, "high": close + 0.0005, "low": close - 0.0005,
                         "close": close, "open_time": 1_700_000_100 + np.arange(n) * STEP})


class FeatureLeakageTests(SimpleTestCase):
    def test_features_ignore_the_future(self):
        df = synth()
        m = 400
        full = build_features(df)
        part = build_features(df.iloc[:m].copy())
        pd.testing.assert_frame_equal(full.iloc[:m], part, check_exact=False, rtol=1e-9)

    def test_changing_future_candles_does_not_change_earlier_features(self):
        df = synth()
        altered = df.copy()
        altered.loc[300:, ["open", "high", "low", "close"]] *= 1.05
        a, b = build_features(df), build_features(altered)
        pd.testing.assert_frame_equal(a.iloc[:300], b.iloc[:300], check_exact=False, rtol=1e-9)

    def test_all_feature_columns_present(self):
        self.assertEqual(list(build_features(synth()).columns), FEATURE_COLUMNS)


class LabelTests(SimpleTestCase):
    def test_up_down_flat(self):
        up = build_labels(ramp(), 4, STEP)
        self.assertEqual(up["label_dir"].iloc[20], 1.0)
        self.assertTrue(np.isnan(up["label_dir"].iloc[-1]))
        self.assertAlmostEqual(up["fwd_ret"].iloc[20], np.log(ramp()["close"].iloc[24] / ramp()["close"].iloc[20]))
        down = build_labels(ramp(slope=-0.001), 4, STEP)
        self.assertEqual(down["label_dir"].iloc[20], -1.0)
        flat = build_labels(ramp(slope=0.0), 4, STEP)
        self.assertEqual(flat["label_dir"].iloc[20], 0.0)

    def test_forward_range_uses_only_the_next_horizon_candles(self):
        df = ramp()
        lab = build_labels(df, 4, STEP)
        atr = ind.atr(df)
        self.assertAlmostEqual(lab["fwd_range_atr"].iloc[20] * atr.iloc[20], 0.004, places=9)


class DatasetTests(SimpleTestCase):
    def test_gaps_drop_affected_rows(self):
        df = synth()
        df.loc[300:, "open_time"] += 100 * STEP
        ds, rep = build_dataset(df, "M15", horizon=4)
        pos = set(ds["pos"])
        for p in range(296, 350):
            self.assertNotIn(p, pos)
        self.assertIn(290, pos)
        self.assertIn(360, pos)
        self.assertEqual(rep["rows_out"], len(ds))

    def test_no_nans_in_output(self):
        ds, _ = build_dataset(synth(), "M15", horizon=4)
        self.assertFalse(ds[FEATURE_COLUMNS + ["label_dir"]].isna().any().any())
        self.assertTrue(set(ds["label_dir"].unique()) <= {-1.0, 0.0, 1.0})

    def test_validation_removes_bad_candles(self):
        df = synth(100)
        df.loc[10, "high"] = df.loc[10, "low"] - 0.01
        clean, rep = validate_candles(df, "M15")
        self.assertEqual((rep["bad_ohlc_removed"], len(clean)), (1, 99))


class SplitTests(SimpleTestCase):
    def test_folds_are_purged_and_ordered(self):
        pos = np.arange(1000)
        folds = walk_forward_splits(pos, 300, 100, horizon=4, embargo=2)
        self.assertEqual(len(folds), 7)
        assert_no_overlap(pos, folds, 4, 2)
        for f in folds:
            self.assertLess(pos[f["train"]].max() + 4 + 2, pos[f["test"]].min())
        self.assertLess(folds[0]["test"].max(), folds[1]["test"].min())

    def test_uses_original_positions_when_rows_were_dropped(self):
        pos = np.r_[np.arange(0, 200), np.arange(260, 700)]
        folds = walk_forward_splits(pos, 150, 50, horizon=4)
        assert_no_overlap(pos, folds, 4)

    def test_rolling_window(self):
        folds = walk_forward_splits(np.arange(1000), 300, 100, 4, train_max=200)
        self.assertTrue(all(len(f["train"]) <= 200 for f in folds))

    def test_overlap_is_detected(self):
        bad = [{"train": np.arange(0, 205), "test": np.arange(200, 300)}]
        with self.assertRaises(ValueError):
            assert_no_overlap(np.arange(1000), bad, 4)

from .evaluate import calibration, class_metrics, trading_result, verdict, wilson
from .experiment import _align, run_walk_forward


class MetricTests(SimpleTestCase):
    def test_wilson(self):
        lo, hi = wilson(50, 100)
        self.assertTrue(lo < 0.5 < hi)
        self.assertEqual(wilson(0, 0), [None, None])
        self.assertGreater(wilson(100, 100)[0], 0.9)

    def test_class_metrics_known_values(self):
        y = np.array([1, 1, -1, 0, 0, 1])
        p = np.array([1, 0, -1, 0, 1, 1])
        m = class_metrics(y, p)
        self.assertAlmostEqual(m["accuracy"], 0.6667, places=4)
        self.assertEqual(m["calls"], 4)
        self.assertAlmostEqual(m["call_hit_rate"], 0.75)
        self.assertEqual(m["directional_accuracy_excl_flat"], 1.0)
        self.assertEqual(m["per_class"]["up"]["precision"], 0.6667)

    def test_calibration_known_values(self):
        proba = np.array([[0.0, 0.1, 0.9], [0.1, 0.8, 0.1]])
        c = calibration(proba, np.array([1, 0]))
        self.assertAlmostEqual(c["brier"], 0.04, places=4)
        self.assertAlmostEqual(c["ece"], 0.15, places=4)
        self.assertEqual(c["bins"][0]["n"], 2)

    def test_trading_result_known_values(self):
        pred = np.array([1, -1, 0, 1])
        fwd = np.array([0.001, -0.0005, 0.01, -0.0002])
        cost = np.full(4, 0.0001)
        r = trading_result(pred, fwd, cost, 1.0)
        self.assertEqual(r["trades"], 3)
        self.assertAlmostEqual(r["turnover"], 0.75)
        self.assertAlmostEqual(r["expectancy_bp"], 3.333, places=3)
        self.assertAlmostEqual(r["total_net_bp"], 10.0, places=2)
        self.assertAlmostEqual(r["profit_factor"], 4.333, places=3)
        self.assertAlmostEqual(r["max_drawdown_bp"], 3.0, places=2)
        self.assertAlmostEqual(trading_result(pred, fwd, cost, 0.0)["expectancy_bp"], 4.333, places=3)
        self.assertEqual(trading_result(np.zeros(4, dtype=int), fwd, cost)["trades"], 0)

    def test_verdict(self):
        self.assertEqual(verdict({"accuracy_ci": [0.6, 0.7]}, {"accuracy_ci": [0.4, 0.5]}),
                         "better_than_best_baseline")
        self.assertEqual(verdict({"accuracy_ci": [0.3, 0.4]}, {"accuracy_ci": [0.5, 0.6]}),
                         "worse_than_best_baseline")
        self.assertEqual(verdict({"accuracy_ci": [0.4, 0.55]}, {"accuracy_ci": [0.5, 0.6]}),
                         "not_distinguishable_from_best_baseline")

    def test_align_fills_missing_classes(self):
        out = _align(np.array([0, 1]), np.array([[0.3, 0.7]]))
        self.assertEqual(out.tolist(), [[0.0, 0.3, 0.7]])


def planted(n=900, seed=0, signal=True):
    rng = np.random.default_rng(seed)
    X = pd.DataFrame(rng.normal(size=(n, len(FEATURE_COLUMNS))), columns=FEATURE_COLUMNS)
    X["rsi_14"] = rng.uniform(0, 100, n)
    X["adx_14"] = rng.uniform(5, 45, n)
    if signal:
        X["label_dir"] = np.where(X["rsi_14"] > 60, 1.0, np.where(X["rsi_14"] < 40, -1.0, 0.0))
    else:
        X["label_dir"] = rng.choice([-1.0, 0.0, 1.0], n)
    X["fwd_ret"] = X["label_dir"] * 0.0005
    return X


class HarnessTests(SimpleTestCase):
    def run_harness(self, signal):
        ds = planted(signal=signal)
        folds = walk_forward_splits(np.arange(len(ds)), 400, 100, horizon=1)
        return run_walk_forward(ds, folds, np.full(len(ds), 0.00005))

    def test_finds_a_planted_signal(self):
        res = self.run_harness(True)
        gb = res["models"]["gradient_boosting"]
        self.assertGreater(gb["accuracy"], 0.85)
        self.assertEqual(gb["verdict_vs_best_baseline"]["result"], "better_than_best_baseline")
        self.assertEqual(res["models"]["always_flat"]["trading"]["1x_spread"]["trades"], 0)

    def test_no_signal_means_no_skill(self):
        res = self.run_harness(False)
        self.assertLess(res["models"]["gradient_boosting"]["accuracy"], 0.5)
        self.assertEqual(res["folds"], 5)
        self.assertEqual(res["test_rows"], 500)

import hashlib
import tempfile
from pathlib import Path

from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings

from accounts.models import User
from .models import DatasetVersion, ExperimentRun, ModelVersion
from .registry import (RegistryError, load_production, load_version,
                       register_version, transition, validation_checks)


def make_dataset(tmp):
    ds = planted(600)
    ds.insert(0, "pos", np.arange(600))
    ds.insert(1, "open_time", 1_700_000_100 + np.arange(600) * 900)
    ds["fwd_range_atr"] = 1.0
    path = Path(tmp) / "t.csv"
    ds.to_csv(path, index=False)
    return DatasetVersion.objects.create(
        name="t", symbol="frxEURUSD", timeframe="M15", horizon=4, k=0.25, rows=600,
        first_time=int(ds["open_time"].iloc[0]), last_time=int(ds["open_time"].iloc[-1]),
        class_counts={}, validation={}, build_report={}, fold_count=3,
        content_hash=hashlib.sha256(path.read_bytes()).hexdigest(), file_path=str(path))


def make_run(dv, good=True):
    res = {"test_rows": 3000 if good else 500, "folds": 5, "models": {"gradient_boosting": {
        "accuracy": 0.5, "accuracy_ci": [0.48, 0.52], "macro_f1": 0.4,
        "calibration": {"brier": 0.6, "ece": 0.03},
        "verdict_vs_best_baseline": {
            "baseline": "always_flat",
            "result": ("better_than_best_baseline" if good
                       else "not_distinguishable_from_best_baseline")},
        "trading": {"1x_spread": {"trades": 150, "expectancy_bp": 1.2},
                    "2x_spread": {"trades": 150, "expectancy_bp": 0.4}}}}}
    return ExperimentRun.objects.create(
        dataset=dv, config={"seed": 7, "dataset_hash": dv.content_hash}, results=res)


class RegistryTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ov = override_settings(MODELS_DIR=Path(tmp.name) / "m", DATASETS_DIR=Path(tmp.name))
        ov.enable()
        self.addCleanup(ov.disable)
        self.owner = User.objects.create_user("own", password="x", role="owner")
        self.analyst = User.objects.create_user("ana", password="x", role="analyst")
        self.dv = make_dataset(tmp.name)
        self.run = make_run(self.dv)

    def reg(self, run=None):
        return register_version(self.dv, run or self.run, "gradient_boosting")

    def promote(self, mv, *stages, replace=False):
        for s in stages:
            transition(mv.pk, s, self.owner, f"to {s}", replace=replace)

    def test_register_creates_experimental_with_verifiable_artifact(self):
        mv = self.reg()
        self.assertEqual((mv.stage, mv.version, mv.fit_rows), ("experimental", 1, 600))
        self.assertEqual(self.reg().version, 2)
        self.assertEqual(sorted(load_version(mv)["classes"]), [-1, 0, 1])
        self.assertEqual(mv.transitions.count(), 1)

    def test_tampered_artifact_is_refused(self):
        mv = self.reg()
        with open(mv.artifact_path, "ab") as fh:
            fh.write(b"x")
        with self.assertRaises(RegistryError):
            load_version(mv)

    def test_validation_blocks_weak_evidence_and_lists_reasons(self):
        mv = self.reg(make_run(self.dv, good=False))
        failed = [c["name"] for c in validation_checks(mv) if not c["passed"]]
        self.assertIn("enough out-of-sample rows", failed)
        self.assertIn("beats best naive baseline", failed)
        with self.assertRaises(RegistryError) as cm:
            transition(mv.pk, "validated", self.owner, "try")
        self.assertIn("Validation failed", str(cm.exception))
        mv.refresh_from_db()
        self.assertEqual(mv.stage, "experimental")

    def test_only_owner_with_note_and_no_skipping(self):
        mv = self.reg()
        with self.assertRaises(RegistryError):
            transition(mv.pk, "validated", self.analyst, "x")
        with self.assertRaises(RegistryError):
            transition(mv.pk, "validated", self.owner, "  ")
        with self.assertRaises(RegistryError):
            transition(mv.pk, "production", self.owner, "skip")
        self.promote(mv, "validated", "approved", "production")
        self.assertEqual(ModelVersion.objects.get(pk=mv.pk).stage, "production")

    def test_production_replacement_needs_explicit_flag(self):
        v1, v2 = self.reg(), self.reg()
        self.promote(v1, "validated", "approved", "production")
        self.promote(v2, "validated", "approved")
        with self.assertRaises(RegistryError):
            transition(v2.pk, "production", self.owner, "swap")
        self.assertEqual(ModelVersion.objects.get(pk=v1.pk).stage, "production")
        transition(v2.pk, "production", self.owner, "swap", replace=True)
        self.assertEqual(ModelVersion.objects.get(pk=v1.pk).stage, "retired")
        self.assertEqual(ModelVersion.objects.filter(stage="production").count(), 1)
        mv, bundle = load_production(v1.name)
        self.assertEqual(mv.pk, v2.pk)
        self.assertIn("model", bundle)

    def test_nothing_in_production_returns_none_not_a_fallback(self):
        mv = self.reg()
        self.promote(mv, "validated", "approved")
        self.assertEqual(load_production(mv.name), (None, None))

    def test_retired_is_final(self):
        mv = self.reg()
        self.promote(mv, "retired")
        with self.assertRaises(RegistryError):
            transition(mv.pk, "validated", self.owner, "again")

    def test_database_blocks_two_production_versions(self):
        v1, v2 = self.reg(), self.reg()
        ModelVersion.objects.filter(pk=v1.pk).update(stage="production")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ModelVersion.objects.filter(pk=v2.pk).update(stage="production")

import math

from market_data.models import Candle

from .forecasting import ForecastError, evaluate_pending, make_forecast
from .models import Forecast, ForecastResult
from .truth import truth_summary

NOW = 1_800_000_000
STEP_S = 900


def store_candles(df, closed_ago=30):
    shift = NOW - closed_ago - STEP_S - int(df["open_time"].iloc[-1])
    Candle.objects.bulk_create([
        Candle(symbol="frxEURUSD", timeframe="M15", open_time=int(r.open_time) + shift,
               open=round(r.open, 5), high=round(r.high, 5), low=round(r.low, 5),
               close=round(r.close, 5), source="test")
        for r in df.itertuples()])


class ForecastBase(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ov = override_settings(MODELS_DIR=Path(tmp.name) / "m", DATASETS_DIR=Path(tmp.name))
        ov.enable()
        self.addCleanup(ov.disable)
        self.dv = make_dataset(tmp.name)
        self.mv = register_version(self.dv, make_run(self.dv), "gradient_boosting")
        store_candles(synth(400))


class ForecastCreationTests(ForecastBase):
    def test_research_needs_flag_and_is_labelled(self):
        with self.assertRaises(ForecastError):
            make_forecast(self.mv, NOW)
        f = make_forecast(self.mv, NOW, allow_research=True)
        self.assertEqual((f.mode, f.stage_at_forecast), ("research", "experimental"))
        self.assertAlmostEqual(f.prob_down + f.prob_flat + f.prob_up, 1.0)
        self.assertIn(f.predicted, (-1, 0, 1))

    def test_production_mode(self):
        ModelVersion.objects.filter(pk=self.mv.pk).update(stage="production")
        self.mv.refresh_from_db()
        self.assertEqual(make_forecast(self.mv, NOW).mode, "production")

    def test_immutable_and_no_duplicates(self):
        f = make_forecast(self.mv, NOW, allow_research=True)
        f.confidence = 0.01
        with self.assertRaises(RuntimeError):
            f.save()
        with self.assertRaises(RuntimeError):
            f.delete()
        self.assertIsNone(make_forecast(self.mv, NOW, allow_research=True))
        self.assertEqual(Forecast.objects.count(), 1)

    def test_refuses_stale_gappy_and_retired(self):
        with self.assertRaises(ForecastError) as cm:
            make_forecast(self.mv, NOW + 10_000, allow_research=True)
        self.assertIn("stale", str(cm.exception))
        ids = list(Candle.objects.order_by("-open_time").values_list("pk", flat=True)[10:13])
        Candle.objects.filter(pk__in=ids).delete()
        with self.assertRaises(ForecastError) as cm:
            make_forecast(self.mv, NOW, allow_research=True)
        self.assertIn("Gap", str(cm.exception))
        ModelVersion.objects.filter(pk=self.mv.pk).update(stage="retired")
        self.mv.refresh_from_db()
        with self.assertRaises(ForecastError):
            make_forecast(self.mv, NOW, allow_research=True)


def manual_forecast(mv, base, predicted=1, momentum=0, spread=0.0001):
    return Forecast.objects.create(
        model_version=mv, mode="research", stage_at_forecast="experimental",
        symbol="frxEURUSD", timeframe="M15", horizon=4, k=0.25, base_time=base,
        base_close=1.1, atr_base=0.001, adx_base=30.0, spread=spread,
        prob_down=0.2, prob_flat=0.3, prob_up=0.5, predicted=predicted,
        confidence=0.5, baseline_momentum=momentum)


def add_after(base, pairs):
    Candle.objects.bulk_create([
        Candle(symbol="frxEURUSD", timeframe="M15", open_time=base + STEP_S * off,
               open=c, high=c, low=c, close=c, source="test") for off, c in pairs])


class EvaluationTests(ForecastBase):
    def setUp(self):
        super().setUp()
        Candle.objects.all().delete()  # each test stores its own later candles

    def test_correct_forecast_is_matched_with_real_candles(self):
        f = manual_forecast(self.mv, 1_000_000, predicted=1, momentum=0)
        add_after(1_000_000, [(1, 1.1002), (2, 1.1003), (3, 1.1001), (4, 1.1005)])
        self.assertEqual(evaluate_pending(1_000_000 + 20 * STEP_S)["evaluated"], 1)
        r = ForecastResult.objects.get(forecast=f)
        self.assertEqual((r.status, r.actual, r.correct, r.baseline_correct), ("evaluated", 1, True, False))
        self.assertAlmostEqual(r.fwd_ret, math.log(1.1005 / 1.1))
        self.assertAlmostEqual(r.net_ret, r.fwd_ret - 0.0001 / 1.1)

    def test_pending_until_candles_exist_then_void(self):
        f = manual_forecast(self.mv, 1_000_000)
        add_after(1_000_000, [(1, 1.1), (2, 1.1), (3, 1.1)])
        self.assertEqual(evaluate_pending(1_000_000 + 5 * STEP_S)["pending"], 1)
        self.assertFalse(ForecastResult.objects.filter(forecast=f).exists())
        self.assertEqual(evaluate_pending(1_000_000 + 10 * STEP_S)["void"], 1)
        self.assertEqual(ForecastResult.objects.get(forecast=f).status, "void")

    def test_gap_makes_forecast_void_not_wrong(self):
        f = manual_forecast(self.mv, 1_000_000)
        add_after(1_000_000, [(1, 1.1), (2, 1.1), (3, 1.1), (10, 1.2)])
        evaluate_pending(1_000_000 + 30 * STEP_S)
        r = ForecastResult.objects.get(forecast=f)
        self.assertEqual((r.status, r.correct), ("void", None))
        self.assertIn("gap", r.reason.lower())

    def test_summary_counts_everything(self):
        manual_forecast(self.mv, 1_000_000, predicted=1)
        manual_forecast(self.mv, 2_000_000, predicted=1)
        manual_forecast(self.mv, 3_000_000, predicted=1)
        add_after(1_000_000, [(i, 1.1005) for i in range(1, 5)])
        add_after(2_000_000, [(i, 1.0995) for i in range(1, 5)])
        evaluate_pending(3_000_000 + STEP_S)
        m = truth_summary()["models"][0]
        self.assertEqual((m["forecasts"], m["evaluated"], m["pending"], m["void"]), (3, 2, 1, 0))
        self.assertEqual(m["model_metrics"]["accuracy"], 0.5)
        self.assertEqual(m["verdict"], "too_few_evaluated_forecasts")
        self.assertFalse(m["enough_evidence"])

from .forecasting import make_vol_forecast, evaluate_vol_pending
from .models import VolForecast, VolForecastResult
from .registry import VOL_ALGO, register_volatility_version
from .truth import vol_truth_summary
from .volatility import fit_baselines, fit_predict, pinball, predict_hour, run_volatility, score


def planted_vol(n=900, seed=0, signal=True):
    rng = np.random.default_rng(seed)
    X = pd.DataFrame(rng.normal(size=(n, len(FEATURE_COLUMNS))), columns=FEATURE_COLUMNS)
    X["adx_14"] = rng.uniform(5, 45, n)
    X["fwd_range_atr"] = np.exp((1.0 * X["atr_pct"] if signal else 0.0) + 0.3 * rng.normal(size=n))
    X["open_time"] = 1_700_000_100 + np.arange(n) * 900
    return X


class VolMetricTests(SimpleTestCase):
    def test_pinball_known_values(self):
        out = pinball(np.array([1.0, 3.0]), np.array([2.0, 2.0]), 0.9)
        self.assertTrue(np.allclose(out, [0.1, 0.9]))

    def test_score_coverage(self):
        y = np.array([1.0, 2.0, 5.0, 0.1])
        s = score(y, np.tile([0.5, 1.0, 3.0], (4, 1)))
        self.assertEqual(s["coverage_80"], 0.5)
        self.assertEqual((s["below_10"], s["above_90"]), (0.25, 0.25))

    def test_hour_baseline_falls_back_to_global(self):
        y = np.r_[np.full(40, 1.0), np.full(10, 9.0)]
        hours = np.r_[np.zeros(40, dtype=int), np.ones(10, dtype=int)]
        glob, by_hour = fit_baselines(y, hours)
        self.assertIn(0, by_hour)
        self.assertNotIn(1, by_hour)
        out = predict_hour(glob, by_hour, np.array([0, 1]))
        self.assertTrue(np.allclose(out[0], [1, 1, 1]))
        self.assertTrue(np.allclose(out[1], glob))

    def test_quantiles_never_cross(self):
        ds = planted_vol(400)
        X = ds[FEATURE_COLUMNS].to_numpy(float)
        q = fit_predict(X[:300], ds["fwd_range_atr"].to_numpy()[:300], X[300:])
        self.assertTrue((np.diff(q, axis=1) >= 0).all())


class VolHarnessTests(SimpleTestCase):
    def go(self, signal):
        ds = planted_vol(signal=signal)
        folds = walk_forward_splits(np.arange(len(ds)), 400, 100, horizon=1)
        return run_volatility(ds, folds)

    def test_finds_planted_volatility_signal(self):
        res = self.go(True)
        s = res["models"]["model"]["skill_vs_best_baseline"]
        self.assertGreater(s["skill"], 0.15)
        self.assertEqual(s["folds_won"], res["folds"])

    def test_noise_shows_no_skill_and_roughly_calibrated_interval(self):
        m = self.go(False)["models"]["model"]
        self.assertLess(m["skill_vs_best_baseline"]["skill"], 0.05)
        self.assertGreater(m["coverage_80"], 0.65)
        self.assertLess(m["coverage_80"], 0.92)


def make_vol_run(dv, good=True):
    s = {"baseline": "hour_of_day_quantiles", "skill": 0.08 if good else 0.0,
         "folds_won": 5 if good else 2, "folds": 5}
    res = {"kind": "volatility", "test_rows": 3000 if good else 500, "folds": 5,
           "best_baseline": "hour_of_day_quantiles",
           "models": {"model": {"mean_pinball": 0.2, "coverage_80": 0.79,
                                "coverage_ci": [0.75, 0.83], "median_mae": 0.3,
                                "skill_vs_best_baseline": s}}}
    return ExperimentRun.objects.create(
        dataset=dv, config={"kind": "volatility", "seed": 7,
                            "dataset_hash": dv.content_hash}, results=res)


class VolRegistryTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ov = override_settings(MODELS_DIR=Path(tmp.name) / "m", DATASETS_DIR=Path(tmp.name))
        ov.enable()
        self.addCleanup(ov.disable)
        self.owner = User.objects.create_user("own", password="x", role="owner")
        self.dv = make_dataset(tmp.name)

    def test_register_validate_promote_and_load(self):
        mv = register_volatility_version(self.dv, make_vol_run(self.dv))
        self.assertEqual((mv.algorithm, mv.stage, mv.name),
                         (VOL_ALGO, "experimental", "frxEURUSD_M15_volatility_h4"))
        for s in ("validated", "approved", "production"):
            transition(mv.pk, s, self.owner, "ok")
        loaded, bundle = load_production(mv.name)
        self.assertEqual(loaded.pk, mv.pk)
        self.assertEqual(bundle["kind"], "volatility")

    def test_weak_evidence_cannot_validate(self):
        mv = register_volatility_version(self.dv, make_vol_run(self.dv, good=False))
        with self.assertRaises(RegistryError) as cm:
            transition(mv.pk, "validated", self.owner, "try")
        self.assertIn("out-of-sample rows", str(cm.exception))
        self.assertIn("skill", str(cm.exception))

    def test_direction_run_is_refused(self):
        with self.assertRaises(RegistryError):
            register_volatility_version(self.dv, make_run(self.dv))


class VolForecastTests(ForecastBase):
    def setUp(self):
        super().setUp()
        self.vmv = register_volatility_version(self.dv, make_vol_run(self.dv))

    def test_research_forecast_has_ordered_interval_and_is_immutable(self):
        with self.assertRaises(ForecastError):
            make_vol_forecast(self.vmv, NOW)
        f = make_vol_forecast(self.vmv, NOW, allow_research=True)
        self.assertEqual(f.mode, "research")
        self.assertLessEqual(f.q10, f.q50)
        self.assertLessEqual(f.q50, f.q90)
        self.assertIsNone(make_vol_forecast(self.vmv, NOW, allow_research=True))
        with self.assertRaises(RuntimeError):
            f.save()

    def test_evaluation_scores_model_and_baseline(self):
        f = VolForecast.objects.create(
            model_version=self.vmv, mode="research", stage_at_forecast="experimental",
            symbol="frxEURUSD", timeframe="M15", horizon=4, base_time=1_000_000,
            base_close=1.1, atr_base=0.001, adx_base=30.0,
            q10=0.5, q50=1.0, q90=2.0, b10=1.0, b50=1.4, b90=1.8)
        add_after(1_000_000, [(1, 1.1010), (2, 1.0995), (3, 1.1005), (4, 1.1000)])
        self.assertEqual(evaluate_vol_pending(1_000_000 + 20 * STEP_S)["evaluated"], 1)
        r = VolForecastResult.objects.get(forecast=f)
        self.assertAlmostEqual(r.actual_ratio, 1.5, places=6)
        self.assertTrue(r.inside_interval)
        self.assertAlmostEqual(r.pinball_model, 0.13333, places=4)
        self.assertAlmostEqual(r.pinball_baseline, 0.04333, places=4)
        s = vol_truth_summary("frxEURUSD")[0]
        self.assertEqual((s["evaluated"], s["pending"]), (1, 0))