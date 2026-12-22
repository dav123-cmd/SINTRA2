from .models_perf import MIN_LIVE
from .stats import MIN_CF


def build_findings(trades, execq, cf, dir_models, vol_models):
    out = []

    def add(severity, kind, subject, message):
        out.append({"severity": severity, "kind": kind, "subject": subject,
                    "message": message})

    if trades["overall"]["trades"] == 0:
        add("info", "evidence", "paper trades",
            "No closed paper trades yet. A strategy verdict needs at least 30 closed "
            "trades for that strategy.")
    for name, s in trades["by_strategy"].items():
        e = s.get("edge")
        if not e:
            continue
        span = f"mean {e['mean']} {e['unit']} per trade, 95% CI {e['ci'][0]} to {e['ci'][1]}"
        if s["verdict"] == "negative_edge":
            add("warning", "strategy", name,
                f"Strategy '{name}' has a negative net edge over {s['trades']} paper trades "
                f"({span}). Consider pausing or reviewing it. Nothing was changed automatically.")
        elif s["verdict"] == "positive_edge":
            add("info", "strategy", name,
                f"Strategy '{name}' has a positive net edge over {s['trades']} paper trades "
                f"({span}). This is paper trading with no commission or financing modelled, "
                "so it is not proof of live profitability.")

    if execq.get("slippage_trades", 0) >= 10 and (execq.get("mean_slippage_pips") or 0) > 0.5:
        add("warning", "execution", "slippage",
            f"Average adverse slippage is {execq['mean_slippage_pips']} pips over "
            f"{execq['slippage_trades']} trades, which eats into every trade's edge.")
    if execq.get("brain_trades", 0) >= 20 and (execq.get("stop_share") or 0) > 0.7:
        add("warning", "execution", "exits",
            f"{execq['stop_share'] * 100:.0f}% of the brain's trades ended at the stop-loss. "
            "Review the entry rules and the stop distance.")

    for cat, tail in (
            ("not_sent", "Evidence on what the unexecuted proposals would have done."),
            ("risk_rejected", "Hypothetical results ignore exit spread and slippage, and "
                              "risk limits are never relaxed automatically.")):
        c = cf["by_category"].get(cat)
        if c and c["resolved"] >= MIN_CF and c.get("mean_r_ci"):
            add("info", "rejected", cat,
                f"{c['resolved']} resolved '{cat.replace('_', ' ')}' setups would have averaged "
                f"{c['mean_r']} R (95% CI {c['mean_r_ci'][0]} to {c['mean_r_ci'][1]}) over "
                f"{24} candles under the default stop and target. {tail}")

    for m in dir_models:
        ov = m["overall"]
        if not ov or m["evaluated"] < MIN_LIVE:
            continue
        hi = ov["ci"][1]
        wf = m.get("walk_forward_accuracy")
        if hi < ov["baseline_accuracy"]:
            add("warning", "model", m["model"],
                f"Live accuracy ({ov['accuracy'] * 100:.1f}%) is below the momentum baseline "
                f"({ov['baseline_accuracy'] * 100:.1f}%) over {m['evaluated']} forecasts. "
                "Recommend review. A replacement would need validation and owner approval.")
        elif wf is not None and hi < wf:
            add("warning", "model", m["model"],
                f"Live accuracy ({ov['accuracy'] * 100:.1f}%) is below the walk-forward "
                f"estimate ({wf * 100:.1f}%), which may mean deterioration or overfitting. "
                "Retraining is a recommendation only and must pass validation and owner approval.")
    for m in vol_models:
        ov = m["overall"]
        if not ov or m["evaluated"] < MIN_LIVE:
            continue
        lo, hi = ov["coverage_ci"]
        if hi < 0.72 or lo > 0.88:
            add("warning", "model", m["model"],
                f"The 80% interval contained {ov['coverage'] * 100:.1f}% of outcomes "
                f"over {m['evaluated']} forecasts, so the intervals are mis-calibrated.")
        if ov["skill"] is not None and ov["skill"] <= -0.02:
            add("warning", "model", m["model"],
                f"The model scores worse than the hour-of-day baseline (skill {ov['skill']}). "
                "Recommend review.")
    return out