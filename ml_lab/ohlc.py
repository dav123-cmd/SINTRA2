import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from intelligence import indicators as ind
from intelligence.scanner import STEP

from .dataset import LOOKBACK
from .evaluate import wilson
from .features import FEATURE_COLUMNS, build_features
from .volatility import BASELINES, QUANTILES, fit_baselines, pinball, predict_hour, score

H = 10
TARGETS = ("close", "high", "low")
MAX_EXTRA = 2        # same gap tolerance as training and evaluation elsewhere
PIP = 0.0001         # EUR/USD style pairs only
ERR_EDGES = [-2.0, -1.0, -0.5, 0.5, 1.0, 2.0]


def n_horizons(ds):
    return sum(1 for c in ds.columns if c.startswith("y_close_"))


def build_targets(df, step, horizons=H):
    """Targets for candle t+h in ATR units relative to the close at t. 'targets_ok' is
    False when the h-th stored candle after t came more than MAX_EXTRA steps late."""
    o, hi, lo, c = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    t = df["open_time"].to_numpy(dtype=float)
    atr = ind.atr(df).to_numpy(dtype=float)
    atr = np.where(atr > 0, atr, np.nan)
    n = len(df)
    cols, ok = {}, np.ones(n, dtype=bool)

    def ahead(a, h):
        out = np.full(n, np.nan)
        if h < n:
            out[:n - h] = a[h:]
        return out

    for h in range(1, horizons + 1):
        ok &= ((ahead(t, h) - t) / step - h) <= MAX_EXTRA
        for name, a in (("close", c), ("high", hi), ("low", lo), ("open", o)):
            cols[f"y_{name}_{h}"] = (ahead(a, h) - c) / atr
    out = pd.DataFrame(cols, index=df.index)
    out["targets_ok"] = ok
    return out


def build_ohlc_dataset(df, timeframe, horizons=H):
    step = STEP[timeframe]
    feats = build_features(df)
    tg = build_targets(df, step, horizons)
    out = pd.concat([df[["open_time"]], feats, tg], axis=1)
    out["pos"] = np.arange(len(df))
    gap = df["open_time"].diff() > (1 + MAX_EXTRA) * step
    bad = gap.rolling(LOOKBACK, min_periods=1).sum() > 0
    ok = out[(~bad) & out["targets_ok"]]
    tcols = [c for c in tg.columns if c.startswith("y_")]
    clean = ok.dropna(subset=FEATURE_COLUMNS + tcols)
    clean = clean[["pos", "open_time"] + FEATURE_COLUMNS + tcols].reset_index(drop=True)
    return clean, {"kind": "ohlc", "horizons": horizons, "rows_in": len(out),
                   "rows_out": len(clean), "dropped": len(out) - len(clean)}


def regressor(q, seed):
    """Fixed settings, never tuned on test results."""
    return HistGradientBoostingRegressor(loss="quantile", quantile=q, max_depth=3,
                                         learning_rate=0.05, max_iter=100, random_state=seed)


def fit_models(X, Y, seed=7):
    models = {}
    for k, y in Y.items():
        ms = []
        for q in QUANTILES:
            m = regressor(q, seed)
            m.fit(X, y)
            ms.append(m)
        models[k] = ms
    return models


def predict_models(models, X):
    return {k: np.sort(np.column_stack([m.predict(X) for m in ms]), axis=1)
            for k, ms in models.items()}


def mean_pinball(y, q):
    return float(np.mean([pinball(y, q[:, i], t).mean() for i, t in enumerate(QUANTILES)]))


def run_ohlc(ds, folds, seed=7):
    nh = n_horizons(ds)
    X = ds[FEATURE_COLUMNS].to_numpy(dtype=float)
    Y = {(t, h): ds[f"y_{t}_{h}"].to_numpy(dtype=float)
         for t in TARGETS for h in range(1, nh + 1)}
    Yopen = {h: ds[f"y_open_{h}"].to_numpy(dtype=float) for h in range(1, nh + 1)}
    hours = ((ds["open_time"].to_numpy() % 86400) // 3600).astype(int)
    names = ["model"] + BASELINES
    preds = {n: {k: [] for k in Y} for n in names}
    fold_pin = {n: [] for n in names}
    for f in folds:
        tr, te = f["train"], f["test"]
        mq = predict_models(fit_models(X[tr], {k: y[tr] for k, y in Y.items()}, seed), X[te])
        acc = {n: [] for n in names}
        for k, y in Y.items():
            glob, by_hour = fit_baselines(y[tr], hours[tr])
            sets = {"model": mq[k], "global_quantiles": np.tile(glob, (len(te), 1)),
                    "hour_of_day_quantiles": predict_hour(glob, by_hour, hours[te])}
            for n, q in sets.items():
                preds[n][k].append(q)
                acc[n].append(mean_pinball(y[te], q))
        for n in names:
            fold_pin[n].append(float(np.mean(acc[n])))

    idx = np.concatenate([f["test"] for f in folds])
    out = {}
    for n in names:
        per = {t: {} for t in TARGETS}
        for (t, h), y in Y.items():
            s = score(y[idx], np.vstack(preds[n][(t, h)]))
            per[t][str(h)] = {k: s[k] for k in ("mean_pinball", "median_mae", "coverage_80",
                                                "coverage_ci", "mean_width")}
        tp = {t: float(np.mean([v["mean_pinball"] for v in per[t].values()])) for t in TARGETS}
        out[n] = {
            "per": per, "target_pinball": {t: round(v, 5) for t, v in tp.items()},
            "mean_pinball": round(float(np.mean(list(tp.values()))), 5),
            "mean_coverage_80": round(float(np.mean(
                [v["coverage_80"] for t in TARGETS for v in per[t].values()])), 4),
            "fold_pinball": [round(v, 5) for v in fold_pin[n]]}

    direction, open_res = {}, {}
    for h in range(1, nh + 1):
        q = np.vstack(preds["model"][("close", h)])
        y = Y[("close", h)][idx]
        m = (y != 0) & (q[:, 1] != 0)
        k, nn = int((np.sign(q[m, 1]) == np.sign(y[m])).sum()), int(m.sum())
        direction[str(h)] = {"n": nn, "accuracy": round(k / nn, 4) if nn else None,
                             "ci": wilson(k, nn),
                             "up_share": round(float((y[m] > 0).mean()), 4) if nn else None}
        yo = Yopen[h][idx]
        pred = np.zeros_like(yo) if h == 1 else np.vstack(preds["model"][("close", h - 1)])[:, 1]
        open_res[str(h)] = {"mae_model": round(float(np.abs(yo - pred).mean()), 4),
                            "mae_persistence": round(float(np.abs(yo).mean()), 4)}

    best = min(BASELINES, key=lambda b: out[b]["mean_pinball"])
    m = out["model"]
    skill = {"overall": round(1 - m["mean_pinball"] / out[best]["mean_pinball"], 4)}
    for t in TARGETS:
        skill[t] = round(1 - m["target_pinball"][t] / out[best]["target_pinball"][t], 4)
    won = sum(1 for a, b in zip(m["fold_pinball"], out[best]["fold_pinball"]) if a < b)
    return {"kind": "ohlc", "horizons": nh, "models": out, "best_baseline": best,
            "skill": skill, "folds_won": won, "folds": len(folds), "test_rows": int(len(idx)),
            "direction": direction, "open": open_res}


def fit_final(ds, seed=7):
    nh = n_horizons(ds)
    X = ds[FEATURE_COLUMNS].to_numpy(dtype=float)
    Y = {(t, h): ds[f"y_{t}_{h}"].to_numpy(dtype=float)
         for t in TARGETS for h in range(1, nh + 1)}
    models = fit_models(X, Y, seed)
    hours = ((ds["open_time"].to_numpy() % 86400) // 3600).astype(int)
    glob_b, hour_b = {}, {}
    for (t, h), y in Y.items():
        g, bh = fit_baselines(y, hours)
        glob_b[f"{t}_{h}"] = [float(v) for v in g]
        hour_b[f"{t}_{h}"] = {int(hh): [float(v) for v in q] for hh, q in bh.items()}
    return {"kind": "ohlc", "horizons": nh, "features": FEATURE_COLUMNS,
            "quantiles": list(QUANTILES),
            "models": {f"{t}_{h}": ms for (t, h), ms in models.items()},
            "global_baseline": glob_b, "hour_baseline": hour_b}


def predict_bundle(bundle, x, hour):
    x2 = x.reshape(1, -1)
    out = {}
    for key, ms in bundle["models"].items():
        q = np.sort(np.array([m.predict(x2)[0] for m in ms]))
        base = bundle["hour_baseline"][key].get(int(hour), bundle["global_baseline"][key])
        out[key] = (q, np.array(base))
    return out


def build_horizons(bundle, x, hour):
    """One dict per horizon, all values in ATR units relative to the base close."""
    pq = predict_bundle(bundle, x, hour)
    out = []
    for h in range(1, bundle["horizons"] + 1):
        row = {"h": h, "open": 0.0 if h == 1 else out[-1]["close"][1]}
        for t in TARGETS:
            q, b = pq[f"{t}_{h}"]
            row[t] = [float(v) for v in q]
            row[f"b_{t}"] = [float(v) for v in b]
        out.append(row)
    return out


def to_prices(c0, atr, horizons):
    """Convert stored ATR-unit forecasts to prices. The predicted candle is made coherent
    (high at least the body top, low at most the body bottom) and flagged when adjusted.
    Interval bands are never adjusted."""
    def px(z):
        return c0 + z * atr

    res = []
    for r in horizons:
        o, c = px(r["open"]), px(r["close"][1])
        hi, lo = px(r["high"][1]), px(r["low"][1])
        adjusted = False
        if hi < max(o, c):
            hi, adjusted = max(o, c), True
        if lo > min(o, c):
            lo, adjusted = min(o, c), True
        z = r["close"][1]
        res.append({"h": r["h"], "open": o, "high": hi, "low": lo, "close": c,
                    "range": hi - lo, "adjusted": adjusted,
                    "direction": "up" if z > 0 else "down" if z < 0 else "flat",
                    "close_band": [px(v) for v in (r["close"][0], r["close"][2])],
                    "high_band": [px(v) for v in (r["high"][0], r["high"][2])],
                    "low_band": [px(v) for v in (r["low"][0], r["low"][2])]})
    return res


def obs_pinball(y, qs):
    return float(np.mean([max(t * (y - q), (t - 1) * (y - q)) for q, t in zip(qs, QUANTILES)]))


def score_horizon(c0, atr, row, candle):
    """Score one horizon against the real candle that followed."""
    actual = {k: float(candle[k]) for k in ("open", "high", "low", "close")}
    z = {k: (v - c0) / atr for k, v in actual.items()}
    q50 = row["close"][1]
    return {
        "actual": actual, "z": z,
        "inside": {t: bool(row[t][0] <= z[t] <= row[t][2]) for t in TARGETS},
        "pinball": {t: [obs_pinball(z[t], row[t]), obs_pinball(z[t], row[f"b_{t}"])]
                    for t in TARGETS},
        "direction_correct": (None if z["close"] == 0 or q50 == 0
                              else bool((z["close"] > 0) == (q50 > 0))),
        "z_err_close": z["close"] - q50,
        "error_close_pips": (z["close"] - q50) * atr / PIP,
        "open_error_pips": (z["open"] - row["open"]) * atr / PIP,
        "open_persist_error_pips": z["open"] * atr / PIP,
    }