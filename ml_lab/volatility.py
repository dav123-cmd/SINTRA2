import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

from .evaluate import wilson
from .features import FEATURE_COLUMNS

QUANTILES = (0.1, 0.5, 0.9)
BASELINES = ["global_quantiles", "hour_of_day_quantiles"]
EPS = 1e-4
MIN_HOUR_ROWS = 30     # conventions, not tuned values
TRENDING_ADX = 25.0
MIN_REGIME_ROWS = 50


def pinball(y, q, tau):
    d = y - q
    return np.maximum(tau * d, (tau - 1) * d)


def make_quantile_models(seed=7):
    """Fixed settings, never tuned on test results."""
    return {t: HistGradientBoostingRegressor(
        loss="quantile", quantile=t, max_depth=3, learning_rate=0.05,
        max_iter=150, random_state=seed) for t in QUANTILES}


def fit_predict(Xtr, ytr, Xte, seed=7):
    z = np.log(np.maximum(ytr, EPS))
    cols = []
    for m in make_quantile_models(seed).values():
        m.fit(Xtr, z)
        cols.append(m.predict(Xte))
    return np.sort(np.exp(np.column_stack(cols)), axis=1)  # quantiles never cross


def fit_baselines(y, hours):
    glob = np.quantile(y, QUANTILES)
    by_hour = {}
    for h in range(24):
        yh = y[hours == h]
        if len(yh) >= MIN_HOUR_ROWS:
            by_hour[h] = np.quantile(yh, QUANTILES)
    return glob, by_hour


def predict_hour(glob, by_hour, hours):
    out = np.tile(glob, (len(hours), 1))
    for i, h in enumerate(hours):
        if int(h) in by_hour:
            out[i] = by_hour[int(h)]
    return out


def score(y, q):
    n = len(y)
    if n == 0:
        return {"n": 0}
    pins = {f"pinball_{int(t * 100)}": float(pinball(y, q[:, i], t).mean())
            for i, t in enumerate(QUANTILES)}
    inside = int(((y >= q[:, 0]) & (y <= q[:, 2])).sum())
    return {
        "n": n, **{k: round(v, 5) for k, v in pins.items()},
        "mean_pinball": round(float(np.mean(list(pins.values()))), 5),
        "median_mae": round(float(np.abs(y - q[:, 1]).mean()), 4),
        "coverage_80": round(inside / n, 4), "coverage_ci": wilson(inside, n),
        "below_10": round(float((y < q[:, 0]).mean()), 4),
        "above_90": round(float((y > q[:, 2]).mean()), 4),
        "mean_width": round(float((q[:, 2] - q[:, 0]).mean()), 4),
    }


def _hours(ds):
    return ((ds["open_time"].to_numpy() % 86400) // 3600).astype(int)


def run_volatility(ds, folds, seed=7):
    X = ds[FEATURE_COLUMNS].to_numpy(dtype=float)
    y = ds["fwd_range_atr"].to_numpy(dtype=float)
    hours, adx = _hours(ds), ds["adx_14"].to_numpy()
    names = ["model"] + BASELINES
    preds = {n: [] for n in names}
    fold_pin = {n: [] for n in names}
    for f in folds:
        tr, te = f["train"], f["test"]
        glob, by_hour = fit_baselines(y[tr], hours[tr])
        sets = {"model": fit_predict(X[tr], y[tr], X[te], seed),
                "global_quantiles": np.tile(glob, (len(te), 1)),
                "hour_of_day_quantiles": predict_hour(glob, by_hour, hours[te])}
        for n, q in sets.items():
            preds[n].append(q)
            fold_pin[n].append(score(y[te], q)["mean_pinball"])

    idx = np.concatenate([f["test"] for f in folds])
    ys = y[idx]
    regime = np.where(adx[idx] >= TRENDING_ADX, "trending", "ranging")
    out = {}
    for n in names:
        q = np.vstack(preds[n])
        res = score(ys, q)
        res["fold_pinball"] = fold_pin[n]
        res["by_regime"] = {}
        for rg in ("trending", "ranging"):
            m = regime == rg
            res["by_regime"][rg] = (score(ys[m], q[m]) if m.sum() >= MIN_REGIME_ROWS
                                    else {"n": int(m.sum()), "note": "too few rows"})
        out[n] = res
    best = min(BASELINES, key=lambda b: out[b]["mean_pinball"])
    m = out["model"]
    wins = sum(1 for a, b in zip(m["fold_pinball"], out[best]["fold_pinball"]) if a < b)
    m["skill_vs_best_baseline"] = {
        "baseline": best, "skill": round(1 - m["mean_pinball"] / out[best]["mean_pinball"], 4),
        "folds_won": wins, "folds": len(folds)}
    return {"kind": "volatility", "models": out, "best_baseline": best,
            "test_rows": int(len(idx)), "folds": len(folds)}


def fit_final(ds, seed=7):
    X = ds[FEATURE_COLUMNS].to_numpy(dtype=float)
    y = ds["fwd_range_atr"].to_numpy(dtype=float)
    z = np.log(np.maximum(y, EPS))
    models = {}
    for t, m in make_quantile_models(seed).items():
        m.fit(X, z)
        models[t] = m
    glob, by_hour = fit_baselines(y, _hours(ds))
    return {"kind": "volatility", "models": models, "features": FEATURE_COLUMNS,
            "quantiles": list(QUANTILES), "global_baseline": [float(v) for v in glob],
            "hour_baseline": {int(h): [float(v) for v in q] for h, q in by_hour.items()}}


def predict_bundle(bundle, x, hour):
    z = np.array([[bundle["models"][t].predict(x.reshape(1, -1))[0]
                   for t in bundle["quantiles"]]])
    base = bundle["hour_baseline"].get(int(hour), bundle["global_baseline"])
    return np.sort(np.exp(z), axis=1)[0], np.array(base)