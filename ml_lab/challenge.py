import numpy as np

from .evaluate import CLASSES, class_metrics, trading_result
from .experiment import _align, make_models
from .features import FEATURE_COLUMNS
from .volatility import QUANTILES, fit_baselines, fit_predict, pinball, predict_hour, score

MIN_FRESH_ROWS = 300   # conventions, not tested values
MIN_TRAIN_ROWS = 200
PURGE_EXTRA = 2        # candles of slack beyond the label horizon


class ChallengeError(Exception):
    pass


def mean_ci(xs):
    """Normal-approximation interval. Consecutive rows overlap, so it is optimistic."""
    xs = np.asarray(xs, dtype=float)
    n = len(xs)
    if n < 2:
        return None
    m = float(xs.mean())
    se = float(xs.std(ddof=1) / np.sqrt(n))
    return m, m - 1.96 * se, m + 1.96 * se


def paired_verdict(diffs):
    """diffs: per-row improvement, positive when the challenger did better."""
    ci = mean_ci(diffs)
    if ci is None:
        return "insufficient", None
    m, lo, hi = ci
    verdict = ("challenger_better" if lo > 0 else "challenger_worse" if hi < 0
               else "not_distinguishable")
    return verdict, {"mean_diff": round(m, 5), "ci": [round(lo, 5), round(hi, 5)],
                     "n": int(len(diffs))}


def split_window(ds, fit_last_time, horizon, step, min_fresh=MIN_FRESH_ROWS,
                 min_train=MIN_TRAIN_ROWS):
    """Window = rows that start after the incumbent's last training label could
    reach. Training rows for the challenger end before the window, with purging."""
    cutoff = int(fit_last_time + (horizon + PURGE_EXTRA) * step)
    test_idx = np.where(ds["open_time"].to_numpy() > cutoff)[0]
    info = {"cutoff_time": cutoff, "fresh_rows": int(len(test_idx))}
    if len(test_idx) < min_fresh:
        return None, None, {**info, "status": "insufficient_fresh_data",
                            "reason": f"{len(test_idx)} rows after the incumbent's training "
                                      f"data; need {min_fresh}."}
    pos = ds["pos"].to_numpy()
    train_idx = np.where(pos + horizon < pos[test_idx[0]])[0]
    if len(train_idx) < min_train:
        return None, None, {**info, "status": "insufficient_training_data",
                            "reason": f"{len(train_idx)} training rows before the window; "
                                      f"need {min_train}."}
    return train_idx, test_idx, {
        **info, "status": "ready", "train_rows": int(len(train_idx)),
        "window_first_time": int(ds["open_time"].iloc[test_idx[0]]),
        "window_last_time": int(ds["open_time"].iloc[test_idx[-1]])}


def compare_direction(ds, train_idx, test_idx, bundle, algorithm, cost, seed=7):
    X = ds[FEATURE_COLUMNS].to_numpy(dtype=float)
    y = ds["label_dir"].to_numpy().astype(int)
    fwd = ds["fwd_ret"].to_numpy(dtype=float)
    ret1 = ds["ret_1"].to_numpy(dtype=float)
    cost = np.asarray(cost, dtype=float)
    if len(np.unique(y[train_idx])) < 2:
        raise ChallengeError("The training window has fewer than two label classes.")
    inc = CLASSES[_align(np.array(bundle["classes"]),
                         bundle["model"].predict_proba(X[test_idx])).argmax(axis=1)]
    model = make_models(seed)[algorithm]
    model.fit(X[train_idx], y[train_idx])
    ch = CLASSES[_align(model.classes_, model.predict_proba(X[test_idx])).argmax(axis=1)]
    yt = y[test_idx]

    def side(pred):
        m = class_metrics(yt, pred)
        t = trading_result(pred, fwd[test_idx], cost[test_idx], 1.0)
        return {"accuracy": m["accuracy"], "accuracy_ci": m["accuracy_ci"],
                "macro_f1": m["macro_f1"], "calls": m["calls"], "trades_1x": t["trades"],
                "net_expectancy_bp_1x": t.get("expectancy_bp")}

    verdict, stats = paired_verdict((ch == yt).astype(float) - (inc == yt).astype(float))
    return {
        "kind": "direction", "rows": int(len(test_idx)), "incumbent": side(inc),
        "challenger": side(ch),
        "baselines": {
            "momentum_last": round(float((np.sign(ret1[test_idx]).astype(int) == yt).mean()), 4),
            "always_flat": round(float((yt == 0).mean()), 4)},
        "paired": stats, "verdict": verdict}


def compare_volatility(ds, train_idx, test_idx, bundle, seed=7):
    X = ds[FEATURE_COLUMNS].to_numpy(dtype=float)
    y = ds["fwd_range_atr"].to_numpy(dtype=float)
    hours = ((ds["open_time"].to_numpy() % 86400) // 3600).astype(int)
    z = np.column_stack([bundle["models"][t].predict(X[test_idx]) for t in bundle["quantiles"]])
    inc_q = np.sort(np.exp(z), axis=1)
    ch_q = fit_predict(X[train_idx], y[train_idx], X[test_idx], seed)
    glob, by_hour = fit_baselines(y[train_idx], hours[train_idx])
    base_q = predict_hour(glob, by_hour, hours[test_idx])
    yt = y[test_idx]

    def per_row(q):
        return np.mean([pinball(yt, q[:, i], t) for i, t in enumerate(QUANTILES)], axis=0)

    def side(q):
        s = score(yt, q)
        return {"mean_pinball": s["mean_pinball"], "coverage_80": s["coverage_80"],
                "median_mae": s["median_mae"]}

    verdict, stats = paired_verdict(per_row(inc_q) - per_row(ch_q))
    return {
        "kind": "volatility", "rows": int(len(test_idx)), "incumbent": side(inc_q),
        "challenger": side(ch_q), "baseline": side(base_q),
        "paired": stats, "verdict": verdict}