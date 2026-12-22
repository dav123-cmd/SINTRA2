import hashlib
import io
import subprocess
from pathlib import Path
from .volatility import fit_final
import joblib
import pandas as pd
import sklearn
from django.conf import settings
from django.db import transaction
from .ohlc import fit_final as fit_ohlc_final
from accounts.models import AuditLog

from .experiment import make_models
from .features import FEATURE_COLUMNS
from .models import ModelVersion, StageTransition

STAGES = ["experimental", "validated", "approved", "production", "retired"]
ALLOWED = {
    "experimental": {"validated", "retired"},
    "validated": {"approved", "retired"},
    "approved": {"production", "retired"},
    "production": {"retired"},
    "retired": set(),
}
# Validation thresholds are conventions I picked, not tested values.
MIN_OOS_ROWS = 2000
MIN_TRADES = 100
CODE_FILES = ["features.py", "labels.py", "dataset.py", "experiment.py",
              "evaluate.py", "splits.py"]


class RegistryError(Exception):
    pass


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def code_version():
    h = hashlib.sha256()
    base = Path(__file__).parent
    for n in CODE_FILES:
        h.update((base / n).read_bytes())
    git = "nogit"
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                             cwd=settings.BASE_DIR, capture_output=True,
                             text=True, timeout=5).stdout.strip()
        git = out or "nogit"
    except Exception:
        pass
    return f"{git}+{h.hexdigest()[:12]}"


def read_dataset(dv):
    try:
        raw = Path(dv.file_path).read_bytes()
    except OSError as exc:
        raise RegistryError(f"Cannot read dataset file: {exc}")
    if _sha(raw) != dv.content_hash:
        raise RegistryError("Dataset file changed since it was built (hash mismatch).")
    return pd.read_csv(io.BytesIO(raw))


def summarise_metrics(run, algorithm):
    m = run.results.get("models", {}).get(algorithm)
    if not m:
        raise RegistryError(f"Experiment run has no results for {algorithm}.")
    t1, t2 = m["trading"]["1x_spread"], m["trading"]["2x_spread"]
    v = m["verdict_vs_best_baseline"]
    return {
        "test_rows": run.results["test_rows"], "folds": run.results.get("folds"),
        "accuracy": m["accuracy"], "accuracy_ci": m["accuracy_ci"],
        "macro_f1": m["macro_f1"],
        "brier": m.get("calibration", {}).get("brier"),
        "ece": m.get("calibration", {}).get("ece"),
        "verdict": v["result"], "best_baseline": v["baseline"],
        "trades_1x": t1.get("trades", 0),
        "net_expectancy_bp_1x": t1.get("expectancy_bp"),
        "net_expectancy_bp_2x": t2.get("expectancy_bp"),
        "evidence_note": "Out-of-sample evidence comes from the walk-forward "
                         "procedure. The stored artifact is the same recipe fitted "
                         "on all dataset rows and has no holdout of its own.",
    }


def register_version(dv, run, algorithm, actor=None):
    if algorithm not in make_models():
        raise RegistryError(f"Unknown algorithm: {algorithm}")
    if run.dataset_id != dv.id:
        raise RegistryError("The experiment run belongs to a different dataset.")
    if run.config.get("dataset_hash") != dv.content_hash:
        raise RegistryError("The experiment run used a different dataset file.")
    ds = read_dataset(dv)
    X = ds[FEATURE_COLUMNS].to_numpy(dtype=float)
    y = ds["label_dir"].to_numpy().astype(int)
    if len(set(y)) < 2:
        raise RegistryError("Dataset has fewer than two label classes.")
    metrics = summarise_metrics(run, algorithm)
    model = make_models(run.config.get("seed", 7))[algorithm]
    model.fit(X, y)

    name = f"{dv.symbol}_{dv.timeframe}_direction_h{dv.horizon}"
    buf = io.BytesIO()
    joblib.dump({"model": model, "features": FEATURE_COLUMNS,
                 "classes": [int(c) for c in model.classes_]}, buf)
    blob = buf.getvalue()

    with transaction.atomic():
        last = (ModelVersion.objects.select_for_update().filter(name=name)
                .order_by("-version").first())
        version = (last.version if last else 0) + 1
        out_dir = Path(settings.MODELS_DIR)
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{name}_v{version}_{algorithm}.joblib"
        path.write_bytes(blob)
        mv = ModelVersion.objects.create(
            name=name, version=version, algorithm=algorithm,
            objective=f"3-class direction over {dv.horizon} candles ({dv.timeframe})",
            dataset=dv, run=run, features=FEATURE_COLUMNS,
            params=model.get_params(deep=False) if algorithm == "gradient_boosting"
            else {"C": 1.0, "max_iter": 1000},
            fit_rows=len(ds), fit_first_time=int(ds["open_time"].iloc[0]),
            fit_last_time=int(ds["open_time"].iloc[-1]), metrics=metrics,
            artifact_path=str(path), artifact_hash=_sha(blob),
            code_version=code_version(),
            library_versions={"scikit-learn": sklearn.__version__,
                              "joblib": joblib.__version__})
        StageTransition.objects.create(
            version=mv, from_stage="", to_stage="experimental", actor=actor,
            note="Registered from experiment run", evidence={"run_id": run.pk})
    return mv


def verify_artifact(mv):
    try:
        blob = Path(mv.artifact_path).read_bytes()
    except OSError as exc:
        raise RegistryError(f"Cannot read model artifact: {exc}")
    if _sha(blob) != mv.artifact_hash:
        raise RegistryError("Model artifact does not match its recorded hash.")
    return blob


def load_version(mv):
    # Pickled files can run code when loaded, so only load files whose hash matches.
    return joblib.load(io.BytesIO(verify_artifact(mv)))


def load_production(name):
    mv = ModelVersion.objects.filter(name=name, stage="production").first()
    return (mv, load_version(mv)) if mv else (None, None)


def validation_checks(mv):

    if mv.algorithm == VOL_ALGO:
        return vol_checks(mv)

    if mv.algorithm == OHLC_ALGO:
        return ohlc_checks(mv)
    checks = []

    def add(name, ok, detail=""):
        checks.append({"name": name, "passed": bool(ok), "detail": detail})

    for label, fn in (("artifact hash matches", lambda: verify_artifact(mv)),
                      ("dataset file matches its hash", lambda: read_dataset(mv.dataset))):
        try:
            fn()
            add(label, True)
        except RegistryError as exc:
            add(label, False, str(exc))
    if mv.run is None:
        add("experiment run linked", False, "no run")
        return checks
    m = summarise_metrics(mv.run, mv.algorithm)
    add("enough out-of-sample rows", m["test_rows"] >= MIN_OOS_ROWS,
        f"{m['test_rows']} rows, need {MIN_OOS_ROWS}")
    add("beats best naive baseline", m["verdict"] == "better_than_best_baseline",
        m["verdict"])
    add("enough trades to judge", m["trades_1x"] >= MIN_TRADES,
        f"{m['trades_1x']} trades, need {MIN_TRADES}")
    add("positive net expectancy at 1x spread",
        (m["net_expectancy_bp_1x"] or 0) > 0, f"{m['net_expectancy_bp_1x']} bp")
    add("positive net expectancy at 2x spread",
        (m["net_expectancy_bp_2x"] or 0) > 0, f"{m['net_expectancy_bp_2x']} bp")
    return checks


def transition(version_id, to_stage, actor, note, replace=False):
    if not (actor and actor.is_authenticated and actor.is_owner):
        raise RegistryError("Only the owner can change a model's stage.")
    note = (note or "").strip()
    if not note:
        raise RegistryError("A note explaining the decision is required.")
    if to_stage not in STAGES:
        raise RegistryError(f"Unknown stage: {to_stage}")

    with transaction.atomic():
        mv = ModelVersion.objects.select_for_update().get(pk=version_id)
        frm = mv.stage
        if to_stage not in ALLOWED[frm]:
            allowed = ", ".join(sorted(ALLOWED[frm])) or "none, this stage is final"
            raise RegistryError(f"Cannot move from {frm} to {to_stage}. Allowed: {allowed}.")
        evidence = {}
        if to_stage == "validated":
            checks = validation_checks(mv)
            evidence["checks"] = checks
            failed = [c for c in checks if not c["passed"]]
            if failed:
                raise RegistryError("Validation failed: " + "; ".join(
                    f"{c['name']} ({c['detail']})" if c["detail"] else c["name"]
                    for c in failed))
        if to_stage == "production":
            verify_artifact(mv)
            current = (ModelVersion.objects.select_for_update()
                       .filter(name=mv.name, stage="production")
                       .exclude(pk=mv.pk).first())
            if current:
                if not replace:
                    raise RegistryError(
                        f"Version {current.version} is already in production. "
                        "Pass --replace to retire it explicitly.")
                current.stage = "retired"
                current.save(update_fields=["stage"])
                StageTransition.objects.create(
                    version=current, from_stage="production", to_stage="retired",
                    actor=actor, note=f"Replaced by version {mv.version}. {note}"[:500])
                evidence["replaced_version"] = current.version
        mv.stage = to_stage
        mv.save(update_fields=["stage"])
        StageTransition.objects.create(version=mv, from_stage=frm, to_stage=to_stage,
                                       actor=actor, note=note[:500], evidence=evidence)
        AuditLog.objects.create(user=actor, action=f"model_stage_{to_stage}",
                                target=f"{mv.name}:v{mv.version}",
                                metadata={"from": frm, "note": note[:500]})
    return mv

VOL_ALGO = "quantile_gbm"


def vol_metrics(run):
    m = run.results["models"]["model"]
    s = m["skill_vs_best_baseline"]
    verdict = ("better_than_best_baseline"
               if s["skill"] >= 0.02 and s["folds_won"] >= 0.7 * s["folds"]
               else "worse_than_best_baseline" if s["skill"] <= -0.02
               else "not_distinguishable_from_best_baseline")
    return {
        "test_rows": run.results["test_rows"], "folds": run.results["folds"],
        "mean_pinball": m["mean_pinball"], "coverage_80": m["coverage_80"],
        "coverage_ci": m["coverage_ci"], "median_mae": m["median_mae"],
        "skill": s["skill"], "folds_won": s["folds_won"],
        "best_baseline": s["baseline"], "verdict": verdict,
        "evidence_note": "Out-of-sample evidence comes from the walk-forward "
                         "procedure. The stored artifact is the same recipe fitted "
                         "on all dataset rows and has no holdout of its own.",
    }


def vol_checks(mv):
    checks = []

    def add(name, ok, detail=""):
        checks.append({"name": name, "passed": bool(ok), "detail": detail})

    for label, fn in (("artifact hash matches", lambda: verify_artifact(mv)),
                      ("dataset file matches its hash", lambda: read_dataset(mv.dataset))):
        try:
            fn()
            add(label, True)
        except RegistryError as exc:
            add(label, False, str(exc))
    if mv.run is None:
        add("experiment run linked", False, "no run")
        return checks
    m = vol_metrics(mv.run)
    add("enough out-of-sample rows", m["test_rows"] >= MIN_OOS_ROWS,
        f"{m['test_rows']} rows, need {MIN_OOS_ROWS}")
    add("beats best baseline by at least 2% pinball skill", m["skill"] >= 0.02,
        f"skill {m['skill']} vs {m['best_baseline']}")
    add("wins at least 70% of folds", m["folds_won"] >= 0.7 * m["folds"],
        f"{m['folds_won']} of {m['folds']}")
    add("80% interval hit rate within 72%-88%", 0.72 <= m["coverage_80"] <= 0.88,
        f"{m['coverage_80']}")
    return checks


def register_volatility_version(dv, run, actor=None):
    if run.config.get("kind") != "volatility":
        raise RegistryError("Experiment run is not a volatility run.")
    if run.dataset_id != dv.id:
        raise RegistryError("The experiment run belongs to a different dataset.")
    if run.config.get("dataset_hash") != dv.content_hash:
        raise RegistryError("The experiment run used a different dataset file.")
    ds = read_dataset(dv)
    if len(ds) < 200:
        raise RegistryError("Dataset is too small to fit a model.")
    metrics = vol_metrics(run)
    bundle = fit_final(ds, run.config.get("seed", 7))
    name = f"{dv.symbol}_{dv.timeframe}_volatility_h{dv.horizon}"
    buf = io.BytesIO()
    joblib.dump(bundle, buf)
    blob = buf.getvalue()
    with transaction.atomic():
        last = (ModelVersion.objects.select_for_update().filter(name=name)
                .order_by("-version").first())
        version = (last.version if last else 0) + 1
        out_dir = Path(settings.MODELS_DIR)
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{name}_v{version}_{VOL_ALGO}.joblib"
        path.write_bytes(blob)
        mv = ModelVersion.objects.create(
            name=name, version=version, algorithm=VOL_ALGO,
            objective=f"10/50/90% quantiles of next {dv.horizon}-candle range in ATR units ({dv.timeframe})",
            dataset=dv, run=run, features=FEATURE_COLUMNS,
            params={"quantiles": [0.1, 0.5, 0.9], "max_depth": 3,
                    "learning_rate": 0.05, "max_iter": 150},
            fit_rows=len(ds), fit_first_time=int(ds["open_time"].iloc[0]),
            fit_last_time=int(ds["open_time"].iloc[-1]), metrics=metrics,
            artifact_path=str(path), artifact_hash=_sha(blob),
            code_version=code_version(),
            library_versions={"scikit-learn": sklearn.__version__,
                              "joblib": joblib.__version__})
        StageTransition.objects.create(
            version=mv, from_stage="", to_stage="experimental", actor=actor,
            note="Registered from volatility experiment run", evidence={"run_id": run.pk})
    return mv

OHLC_ALGO = "ohlc_quantile_gbm"


def ohlc_metrics(run):
    r = run.results
    m, s = r["models"]["model"], r["skill"]
    won, folds = r["folds_won"], r["folds"]
    verdict = ("better_than_best_baseline" if s["overall"] >= 0.02 and won >= 0.7 * folds
               else "worse_than_best_baseline" if s["overall"] <= -0.02
               else "not_distinguishable_from_best_baseline")
    return {
        "test_rows": r["test_rows"], "folds": folds, "horizons": r["horizons"],
        "mean_pinball": m["mean_pinball"], "coverage_80": m["mean_coverage_80"],
        "skill": s["overall"], "skill_close": s["close"], "skill_high": s["high"],
        "skill_low": s["low"], "folds_won": won, "best_baseline": r["best_baseline"],
        "verdict": verdict,
        "evidence_note": "Out-of-sample evidence comes from the walk-forward procedure. "
                         "The stored artifact is the same recipe fitted on the dataset rows "
                         "and has no holdout of its own."}


def ohlc_checks(mv):
    checks = []

    def add(name, ok, detail=""):
        checks.append({"name": name, "passed": bool(ok), "detail": detail})

    for label, fn in (("artifact hash matches", lambda: verify_artifact(mv)),
                      ("dataset file matches its hash", lambda: read_dataset(mv.dataset))):
        try:
            fn()
            add(label, True)
        except RegistryError as exc:
            add(label, False, str(exc))
    if mv.run is None:
        add("experiment run linked", False, "no run")
        return checks
    m = ohlc_metrics(mv.run)
    add("enough out-of-sample rows", m["test_rows"] >= MIN_OOS_ROWS,
        f"{m['test_rows']} rows, need {MIN_OOS_ROWS}")
    add("beats best baseline by at least 2% pinball skill", m["skill"] >= 0.02,
        f"overall skill {m['skill']} vs {m['best_baseline']}")
    add("close-price forecasts are not worse than the baseline", m["skill_close"] >= 0,
        f"close skill {m['skill_close']} (high {m['skill_high']}, low {m['skill_low']})")
    add("wins at least 70% of folds", m["folds_won"] >= 0.7 * m["folds"],
        f"{m['folds_won']} of {m['folds']}")
    add("mean 80% interval hit rate within 72%-88%", 0.72 <= m["coverage_80"] <= 0.88,
        f"{m['coverage_80']}")
    return checks


def register_ohlc_version(dv, run, actor=None):
    if run.config.get("kind") != "ohlc":
        raise RegistryError("Experiment run is not an OHLC run.")
    if run.dataset_id != dv.id:
        raise RegistryError("The experiment run belongs to a different dataset.")
    if run.config.get("dataset_hash") != dv.content_hash:
        raise RegistryError("The experiment run used a different dataset file.")
    ds = read_dataset(dv)
    recent = int(run.config.get("recent_rows") or 0)
    if recent:  # fit on the same rows the experiment used
        ds = ds.tail(recent).reset_index(drop=True)
    if len(ds) < 200:
        raise RegistryError("Dataset is too small to fit a model.")
    metrics = ohlc_metrics(run)
    bundle = fit_ohlc_final(ds, run.config.get("seed", 7))
    name = f"{dv.symbol}_{dv.timeframe}_ohlc_h{dv.horizon}"
    buf = io.BytesIO()
    joblib.dump(bundle, buf)
    blob = buf.getvalue()
    with transaction.atomic():
        last = (ModelVersion.objects.select_for_update().filter(name=name)
                .order_by("-version").first())
        version = (last.version if last else 0) + 1
        out_dir = Path(settings.MODELS_DIR)
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{name}_v{version}_{OHLC_ALGO}.joblib"
        path.write_bytes(blob)
        mv = ModelVersion.objects.create(
            name=name, version=version, algorithm=OHLC_ALGO,
            objective=(f"10/50/90% quantiles of close, high and low for each of the next "
                       f"{dv.horizon} candles in ATR units ({dv.timeframe})"),
            dataset=dv, run=run, features=FEATURE_COLUMNS,
            params={"quantiles": [0.1, 0.5, 0.9], "max_depth": 3, "learning_rate": 0.05,
                    "max_iter": 100, "models": 9 * dv.horizon},
            fit_rows=len(ds), fit_first_time=int(ds["open_time"].iloc[0]),
            fit_last_time=int(ds["open_time"].iloc[-1]), metrics=metrics,
            artifact_path=str(path), artifact_hash=_sha(blob), code_version=code_version(),
            library_versions={"scikit-learn": sklearn.__version__, "joblib": joblib.__version__})
        StageTransition.objects.create(
            version=mv, from_stage="", to_stage="experimental", actor=actor,
            note="Registered from OHLC experiment run", evidence={"run_id": run.pk})
    return mv