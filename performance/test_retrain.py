import tempfile
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from accounts.models import AuditLog, User
from market_data.models import Candle
from ml_lab.challenge import (ChallengeError, compare_direction, compare_volatility,
                              paired_verdict, split_window)
from ml_lab.experiment import make_models
from ml_lab.features import FEATURE_COLUMNS
from ml_lab.models import DatasetVersion, ModelVersion
from ml_lab.pipeline import build_dataset_version, run_direction_experiment
from ml_lab.registry import register_version
from ml_lab.volatility import fit_final

from .models import PerformanceSnapshot, RetrainRun
from .retrain import RetrainError, recommend, retrain_due, run_retrain

STEP = 900


def planted(n=1000, seed=0):
    rng = np.random.default_rng(seed)
    X = pd.DataFrame(rng.normal(size=(n, len(FEATURE_COLUMNS))), columns=FEATURE_COLUMNS)
    X["rsi_14"] = rng.uniform(0, 100, n)
    X["adx_14"] = rng.uniform(5, 45, n)
    X["label_dir"] = np.where(X["rsi_14"] > 60, 1.0, np.where(X["rsi_14"] < 40, -1.0, 0.0))
    X["fwd_ret"] = X["label_dir"] * 0.0005
    X["fwd_range_atr"] = np.exp(1.0 * X["atr_pct"] + 0.3 * rng.normal(size=n))
    X.insert(0, "pos", np.arange(n))
    X.insert(1, "open_time", 1_700_000_100 + np.arange(n) * STEP)
    return X


def direction_bundle(ds, idx, labels=None, algorithm="gradient_boosting"):
    X = ds[FEATURE_COLUMNS].to_numpy(dtype=float)
    y = ds["label_dir"].to_numpy().astype(int) if labels is None else labels
    y = np.asarray(y)[idx]
    model = make_models(7)[algorithm]
    model.fit(X[idx], y)
    return {"model": model, "features": FEATURE_COLUMNS,
            "classes": [int(c) for c in model.classes_]}


class WindowTests(SimpleTestCase):
    def frame(self):
        return pd.DataFrame({"pos": np.arange(1000),
                             "open_time": 1_000_000 + np.arange(1000) * STEP})

    def test_window_starts_after_the_incumbents_labels_and_training_is_purged(self):
        ds = self.frame()
        tr, te, info = split_window(ds, 1_000_000 + 599 * STEP, 4, STEP)
        self.assertEqual(info["status"], "ready")
        self.assertEqual((int(te[0]), info["fresh_rows"]), (606, 394))
        self.assertEqual(int(tr.max()), 601)
        self.assertLess(int(tr.max()) + 4, int(te[0]))

    def test_too_little_fresh_or_training_data(self):
        ds = self.frame()
        self.assertEqual(split_window(ds, 1_000_000 + 900 * STEP, 4, STEP)[2]["status"],
                         "insufficient_fresh_data")
        self.assertEqual(split_window(ds, 1_000_000 + 50 * STEP, 4, STEP)[2]["status"],
                         "insufficient_training_data")
        self.assertIsNone(split_window(ds, 1_000_000 + 900 * STEP, 4, STEP)[0])


class PairedTests(SimpleTestCase):
    def test_verdicts(self):
        self.assertEqual(paired_verdict(np.ones(50) + np.linspace(0, 0.1, 50))[0], "challenger_better")
        self.assertEqual(paired_verdict(-np.ones(50) + np.linspace(0, 0.1, 50))[0], "challenger_worse")
        self.assertEqual(paired_verdict(np.array([1.0, -1.0] * 25))[0], "not_distinguishable")
        self.assertEqual(paired_verdict(np.zeros(30))[0], "not_distinguishable")
        self.assertEqual(paired_verdict(np.array([1.0])), ("insufficient", None))


class CompareDirectionTests(SimpleTestCase):
    def test_bad_incumbent_loses_to_a_challenger_trained_on_the_signal(self):
        ds = planted()
        junk = np.random.default_rng(1).choice([-1, 0, 1], size=600)
        bundle = direction_bundle(ds, np.arange(600), labels=junk)
        r = compare_direction(ds, np.arange(0, 794), np.arange(800, 1000), bundle,
                              "gradient_boosting", np.full(len(ds), 0.0001 / 1.1))
        self.assertEqual(r["verdict"], "challenger_better")
        self.assertGreater(r["challenger"]["accuracy"], 0.9)
        self.assertLess(r["incumbent"]["accuracy"], 0.6)
        self.assertGreater(r["paired"]["ci"][0], 0)
        self.assertEqual(r["rows"], 200)

    def test_identical_recipe_and_data_is_not_distinguishable(self):
        ds = planted()
        idx = np.arange(0, 794)
        bundle = direction_bundle(ds, idx)
        r = compare_direction(ds, idx, np.arange(800, 1000), bundle, "gradient_boosting",
                              np.full(len(ds), 0.0001 / 1.1))
        self.assertEqual((r["verdict"], r["paired"]["mean_diff"]),
                         ("not_distinguishable", 0.0))

    def test_single_class_training_window_is_refused(self):
        ds = planted()
        ds["label_dir"] = 0.0
        with self.assertRaises(ChallengeError):
            compare_direction(ds, np.arange(0, 794), np.arange(800, 1000),
                              direction_bundle(planted(), np.arange(600)),
                              "gradient_boosting", np.full(len(ds), 0.0001))


class CompareVolatilityTests(SimpleTestCase):
    def test_bundle_trained_on_noise_loses_to_one_trained_on_the_signal(self):
        ds = planted(900)
        noisy = ds.copy()
        noisy["fwd_range_atr"] = np.random.default_rng(2).permutation(ds["fwd_range_atr"].to_numpy())
        bundle = fit_final(noisy.iloc[:500].reset_index(drop=True))
        r = compare_volatility(ds, np.arange(0, 690), np.arange(700, 900), bundle)
        self.assertEqual(r["verdict"], "challenger_better")
        self.assertLess(r["challenger"]["mean_pinball"], r["incumbent"]["mean_pinball"])
        self.assertIn("mean_pinball", r["baseline"])


class RecommendTests(SimpleTestCase):
    def test_mapping(self):
        ok, bad = [{"passed": True}], [{"passed": True}, {"passed": False}]
        better = {"status": "compared", "verdict": "challenger_better"}
        self.assertEqual(recommend(better, ok), "propose_replacement")
        self.assertEqual(recommend(better, bad), "blocked_validation")
        for v in ("challenger_worse", "not_distinguishable", "insufficient"):
            self.assertEqual(recommend({"status": "compared", "verdict": v}, ok), "keep_incumbent")
        self.assertEqual(recommend({"status": "insufficient_fresh_data"}, ok), "insufficient_data")


def make_dv(name="d1"):
    return DatasetVersion.objects.create(
        name=name, symbol="frxEURUSD", timeframe="M15", horizon=4, k=0.25, rows=1000,
        first_time=1_000_000, last_time=1_900_000, class_counts={}, validation={},
        build_report={}, fold_count=3, content_hash="h", file_path="x")


def make_mv(dv, algorithm="gradient_boosting", version=1, stage="experimental",
            fit_last_time=1_000_000, fit_rows=1000):
    return ModelVersion.objects.create(
        name="frxEURUSD_M15_direction_h4", version=version, algorithm=algorithm,
        objective="o", stage=stage, dataset=dv, run=None, features=[], params={},
        fit_rows=fit_rows, fit_first_time=0, fit_last_time=fit_last_time, metrics={},
        artifact_path="/nonexistent/x.joblib", artifact_hash="h", code_version="c",
        library_versions={})


def store_candles(start, stop, base=1_000_000):
    Candle.objects.bulk_create([
        Candle(symbol="frxEURUSD", timeframe="M15", open_time=base + STEP * i,
               open=Decimal("1.1"), high=Decimal("1.1005"), low=Decimal("1.0995"),
               close=Decimal("1.1"), source="t") for i in range(start, stop)])


class DueTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.mv = make_mv(make_dv())

    def test_not_due_without_new_data_or_warning(self):
        store_candles(1, 11)
        due, why = retrain_due(self.mv, self.now)
        self.assertFalse(due)
        self.assertIn("Not due", why)

    def test_due_with_enough_new_candles(self):
        store_candles(1, 701)
        due, why = retrain_due(self.mv, self.now)
        self.assertTrue(due)
        self.assertIn("700 new candles", why)

    def test_due_with_a_model_warning_for_this_exact_model(self):
        PerformanceSnapshot.objects.create(
            inputs={}, trades_closed=0, cf_resolved=0, forecasts_evaluated=0,
            report={"findings": [
                {"severity": "warning", "kind": "model", "subject": "other v9", "message": "no"},
                {"severity": "warning", "kind": "model",
                 "subject": "frxEURUSD_M15_direction_h4 v1", "message": "accuracy fell"}]})
        due, why = retrain_due(self.mv, self.now)
        self.assertTrue(due)
        self.assertTrue(why.startswith("Performance finding"))

    def test_cooldown_after_a_completed_run_but_not_after_a_failed_one(self):
        RetrainRun.objects.create(incumbent=self.mv, trigger="t", status="failed")
        store_candles(1, 701)
        self.assertTrue(retrain_due(self.mv, self.now)[0])
        RetrainRun.objects.create(incumbent=self.mv, trigger="t", status="completed")
        due, why = retrain_due(self.mv, self.now)
        self.assertFalse(due)
        self.assertIn("Cooldown", why)


class RunFailureTests(TestCase):
    def test_refuses_retired_and_unsupported_models(self):
        dv = make_dv()
        with self.assertRaises(RetrainError):
            run_retrain(make_mv(dv, stage="retired"))
        with self.assertRaises(RetrainError):
            run_retrain(make_mv(dv, algorithm="mystery", version=2))
        self.assertEqual(RetrainRun.objects.count(), 0)

    def test_unreadable_artifact_is_recorded_as_a_failed_run(self):
        mv = make_mv(make_dv())
        run = run_retrain(mv, timezone.now(), "test")
        self.assertEqual((run.status, run.challenger, run.recommendation), ("failed", None, ""))
        self.assertIn("artifact", run.detail)
        self.assertTrue(AuditLog.objects.filter(action="retrain_run").exists())
        run.detail = "edited"
        with self.assertRaises(RuntimeError):
            run.save()
        with self.assertRaises(RuntimeError):
            run.delete()


def series(n, seed=3):
    rng = np.random.default_rng(seed)
    close = np.round(1.1 + np.cumsum(rng.normal(0, 0.0005, n)), 5)
    open_ = np.r_[close[0], close[:-1]]
    high = np.round(np.maximum(open_, close) + np.abs(rng.normal(0, 0.0002, n)), 5)
    low = np.round(np.minimum(open_, close) - np.abs(rng.normal(0, 0.0002, n)), 5)
    return open_, high, low, close


def put(data, start, stop):
    o, h, l, c = data
    Candle.objects.bulk_create([
        Candle(symbol="frxEURUSD", timeframe="M15", open_time=1_700_000_100 + STEP * i,
               open=Decimal(f"{o[i]:.5f}"), high=Decimal(f"{h[i]:.5f}"),
               low=Decimal(f"{l[i]:.5f}"), close=Decimal(f"{c[i]:.5f}"), source="t")
        for i in range(start, stop)])


class EndToEndTests(TestCase):
    def test_full_retrain_registers_an_experimental_challenger_and_changes_nothing_else(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ov = override_settings(MODELS_DIR=Path(tmp.name) / "m", DATASETS_DIR=Path(tmp.name))
        ov.enable()
        self.addCleanup(ov.disable)
        data = series(1500)
        put(data, 0, 800)
        dv1 = build_dataset_version("frxEURUSD", "M15", 4, 0.25)
        inc = register_version(dv1, run_direction_experiment(dv1), "logistic_regression")
        put(data, 800, 1500)

        run = run_retrain(inc, timezone.now(), "test")
        self.assertEqual(run.status, "completed", run.detail)
        c = run.comparison
        self.assertEqual((c["status"], c["kind"]), ("compared", "direction"))
        self.assertGreaterEqual(c["fresh_rows"], 300)
        self.assertIn(c["verdict"], ("challenger_better", "challenger_worse", "not_distinguishable"))
        self.assertIn(run.recommendation, ("propose_replacement", "blocked_validation",
                                           "keep_incumbent"))
        ch = run.challenger
        self.assertEqual((ch.version, ch.stage, ch.algorithm), (2, "experimental", "logistic_regression"))
        self.assertNotEqual(ch.dataset_id, inc.dataset_id)
        self.assertGreater(ch.fit_last_time, inc.fit_last_time)
        inc.refresh_from_db()
        self.assertEqual(inc.stage, "experimental")
        self.assertFalse(ModelVersion.objects.filter(stage="production").exists())
        self.assertTrue(run.validation)  # the checks ran and are stored


class ApiTests(TestCase):
    def test_login_required_and_listing(self):
        self.assertIn(self.client.get("/api/performance/retrain/").status_code, (401, 403))
        user = User.objects.create_user("own", password="x", role="owner")
        self.client.force_login(user)
        mv = make_mv(make_dv())
        RetrainRun.objects.create(incumbent=mv, trigger="t", status="failed", detail="boom")
        d = self.client.get("/api/performance/retrain/").json()
        self.assertEqual((len(d), d[0]["status"], d[0]["detail"]), (1, "failed", "boom"))
        self.assertIsNone(d[0]["challenger"])