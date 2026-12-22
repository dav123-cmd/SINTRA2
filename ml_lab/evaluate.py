import numpy as np
from sklearn.metrics import precision_recall_fscore_support

CLASSES = np.array([-1, 0, 1])
NAMES = ["down", "flat", "up"]
BP = 1e4


def wilson(k, n, z=1.96):
    if n == 0:
        return [None, None]
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(float(c - h), 4), round(float(c + h), 4)]


def class_metrics(y, pred):
    n = len(y)
    if n == 0:
        return {"n": 0}
    correct = int((y == pred).sum())
    p, r, f, _ = precision_recall_fscore_support(
        y, pred, labels=CLASSES, zero_division=0)
    called = pred != 0
    n_called = int(called.sum())
    hits = int((y[called] == pred[called]).sum())
    both = called & (y != 0)
    n_both = int(both.sum())
    dir_k = int((y[both] == pred[both]).sum())
    return {
        "n": n,
        "accuracy": round(correct / n, 4),
        "accuracy_ci": wilson(correct, n),
        "macro_f1": round(float(f.mean()), 4),
        "per_class": {
            nm: {"precision": round(float(p[i]), 4), "recall": round(float(r[i]), 4),
                 "f1": round(float(f[i]), 4)} for i, nm in enumerate(NAMES)},
        "calls": n_called,
        "call_hit_rate": round(hits / n_called, 4) if n_called else None,
        "call_hit_ci": wilson(hits, n_called),
        "directional_accuracy_excl_flat": round(dir_k / n_both, 4) if n_both else None,
        "directional_n_excl_flat": n_both,
        "predicted_share": {nm: round(float((pred == c).mean()), 4)
                            for c, nm in zip(CLASSES, NAMES)},
        "actual_share": {nm: round(float((y == c).mean()), 4)
                         for c, nm in zip(CLASSES, NAMES)},
    }


def calibration(proba, y, edges=(0.0, 0.4, 0.5, 0.6, 0.7, 1.0001)):
    """Reliability of the model's top-class confidence, plus multiclass Brier."""
    conf = proba.max(axis=1)
    pred = CLASSES[proba.argmax(axis=1)]
    hit = pred == y
    onehot = (y[:, None] == CLASSES[None, :]).astype(float)
    brier = float(((proba - onehot) ** 2).sum(axis=1).mean())
    rows, ece = [], 0.0
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (conf >= lo) & (conf < hi)
        k = int(m.sum())
        if k == 0:
            continue
        c, a = float(conf[m].mean()), float(hit[m].mean())
        ece += k / len(y) * abs(a - c)
        rows.append({"bin": f"{lo:.1f}-{min(hi, 1.0):.1f}", "n": k,
                     "mean_confidence": round(c, 4), "accuracy": round(a, 4)})
    return {"brier": round(brier, 4), "ece": round(ece, 4), "bins": rows}


def trading_result(pred, fwd_ret, cost, mult=1.0):
    """Take every non-flat call as a trade held for the label horizon, paying
    mult x spread. Calls overlap in time, so this is a diagnostic, not a
    realisable equity curve."""
    trade = pred != 0
    n = int(trade.sum())
    if n == 0:
        return {"trades": 0, "turnover": 0.0}
    net = pred[trade] * fwd_ret[trade] - mult * cost[trade]
    wins, losses = net[net > 0].sum(), -net[net < 0].sum()
    eq = np.cumsum(net)
    dd = float((np.maximum.accumulate(eq) - eq).max())
    sd = float(net.std(ddof=1)) if n > 1 else 0.0
    return {
        "trades": n,
        "turnover": round(n / len(pred), 4),
        "expectancy_bp": round(float(net.mean()) * BP, 3),
        "total_net_bp": round(float(net.sum()) * BP, 2),
        "profit_factor": round(float(wins / losses), 3) if losses > 0 else None,
        "max_drawdown_bp": round(dd * BP, 2),
        "sharpe_per_trade": round(float(net.mean()) / sd, 4) if sd > 0 else None,
    }


def verdict(model, baseline):
    """Compare accuracy confidence intervals. Rows in a walk-forward test are
    autocorrelated, so the real uncertainty is wider than these intervals."""
    m, b = model["accuracy_ci"], baseline["accuracy_ci"]
    if m[0] > b[1]:
        return "better_than_best_baseline"
    if m[1] < b[0]:
        return "worse_than_best_baseline"
    return "not_distinguishable_from_best_baseline"