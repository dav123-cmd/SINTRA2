import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from .evaluate import CLASSES, calibration, class_metrics, trading_result, verdict
from .features import FEATURE_COLUMNS

SPREAD_MULTS = (0.0, 1.0, 2.0, 3.0)
TRENDING_ADX = 25.0   # convention, not tuned
MIN_REGIME_ROWS = 50
BASELINES = ["always_flat", "momentum_last", "majority_train"]


def make_models(seed=7):
    """Fixed settings, chosen once and never tuned on test results."""
    return {
        "logistic_regression": Pipeline([
            ("scale", StandardScaler()),
            ("clf", LogisticRegression(max_iter=1000, C=1.0)),
        ]),
        "gradient_boosting": HistGradientBoostingClassifier(
            max_depth=3, learning_rate=0.05, max_iter=150, random_state=seed),
    }


def _align(classes, proba):
    out = np.zeros((proba.shape[0], len(CLASSES)))
    for j, c in enumerate(classes):
        out[:, list(CLASSES).index(int(c))] = proba[:, j]
    return out


def _prior(y):
    counts = np.array([(y == c).sum() for c in CLASSES], dtype=float)
    return counts / counts.sum()


def run_walk_forward(ds, folds, cost, seed=7):
    X = ds[FEATURE_COLUMNS].to_numpy(dtype=float)
    y = ds["label_dir"].to_numpy().astype(int)
    ret1 = ds["ret_1"].to_numpy()
    fwd = ds["fwd_ret"].to_numpy()
    adx = ds["adx_14"].to_numpy()
    cost = np.asarray(cost, dtype=float)

    model_names = list(make_models(seed))
    names = model_names + BASELINES
    prob_names = model_names + ["majority_train"]
    preds = {n: [] for n in names}
    probas = {n: [] for n in prob_names}
    fold_acc = {n: [] for n in names}

    for f in folds:
        tr, te = f["train"], f["test"]
        prior = _prior(y[tr])

        def record(name, pred, proba=None):
            preds[name].append(pred)
            fold_acc[name].append(round(float((pred == y[te]).mean()), 4))
            if proba is not None:
                probas[name].append(proba)

        for name, model in make_models(seed).items():
            if len(np.unique(y[tr])) < 2:
                proba = np.tile(prior, (len(te), 1))
            else:
                model.fit(X[tr], y[tr])  # scaler is fitted on this fold's training rows only
                proba = _align(model.classes_, model.predict_proba(X[te]))
            record(name, CLASSES[proba.argmax(axis=1)], proba)
        record("always_flat", np.zeros(len(te), dtype=int))
        record("momentum_last", np.sign(ret1[te]).astype(int))
        record("majority_train", np.full(len(te), CLASSES[prior.argmax()]),
               np.tile(prior, (len(te), 1)))

    test_idx = np.concatenate([f["test"] for f in folds])
    ys, fw, cs = y[test_idx], fwd[test_idx], cost[test_idx]
    regime = np.where(adx[test_idx] >= TRENDING_ADX, "trending", "ranging")

    out = {}
    for n in names:
        p = np.concatenate(preds[n])
        res = class_metrics(ys, p)
        res["fold_accuracy"] = fold_acc[n]
        if n in probas:
            res["calibration"] = calibration(np.vstack(probas[n]), ys)
        res["trading"] = {f"{m:g}x_spread": trading_result(p, fw, cs, m)
                          for m in SPREAD_MULTS}
        res["by_regime"] = {}
        for rg in ("trending", "ranging"):
            m = regime == rg
            res["by_regime"][rg] = (class_metrics(ys[m], p[m]) if m.sum() >= MIN_REGIME_ROWS
                                    else {"n": int(m.sum()), "note": "too few rows to judge"})
        out[n] = res

    best = max(BASELINES, key=lambda b: out[b]["accuracy"])
    for n in model_names:
        out[n]["verdict_vs_best_baseline"] = {
            "baseline": best, "result": verdict(out[n], out[best])}
    return {"models": out, "best_baseline": best,
            "test_rows": int(len(test_idx)), "folds": len(folds)}