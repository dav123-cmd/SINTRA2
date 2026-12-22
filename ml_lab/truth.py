import numpy as np

from .evaluate import calibration, class_metrics, trading_result, verdict
from .models import Forecast, ForecastResult, ModelVersion,VolForecast, VolForecastResult
from .evaluate import wilson
MIN_LIVE_EVAL = 200  # a convention; fewer evaluated forecasts cannot support a verdict
import time
import numpy as np
from intelligence.scanner import STEP

from .models import OhlcForecast, OhlcHorizonResult
from .ohlc import ERR_EDGES, TARGETS, to_prices

def _model_summary(mv, symbol):
    fs = Forecast.objects.filter(model_version=mv, symbol=symbol)
    total = fs.count()
    results = list(ForecastResult.objects.filter(
        forecast__model_version=mv, forecast__symbol=symbol)
        .select_related("forecast").order_by("forecast__base_time"))
    ev = [r for r in results if r.status == "evaluated"]
    out = {
        "model": f"{mv.name} v{mv.version}", "model_id": mv.pk,
        "algorithm": mv.algorithm, "stage": mv.stage, "forecasts": total,
        "by_mode": {m: fs.filter(mode=m).count() for m in ("production", "research")},
        "evaluated": len(ev), "void": sum(r.status == "void" for r in results),
        "pending": fs.filter(result__isnull=True).count(), "min_for_verdict": MIN_LIVE_EVAL,
        "enough_evidence": len(ev) >= MIN_LIVE_EVAL,
    }
    if not ev:
        return out
    y = np.array([r.actual for r in ev])
    pred = np.array([r.forecast.predicted for r in ev])
    mom = np.array([r.forecast.baseline_momentum for r in ev])
    proba = np.array([[r.forecast.prob_down, r.forecast.prob_flat, r.forecast.prob_up]
                      for r in ev])
    m = class_metrics(y, pred)
    baselines = {"momentum_last": class_metrics(y, mom),
                 "always_flat": class_metrics(y, np.zeros(len(y), dtype=int))}
    best = max(baselines, key=lambda b: baselines[b]["accuracy"])
    out.update({
        "model_metrics": m, "baselines": baselines, "best_baseline": best,
        "calibration": calibration(proba, y),
        "verdict": (verdict(m, baselines[best]) if len(ev) >= MIN_LIVE_EVAL
                    else "too_few_evaluated_forecasts"),
    })
    fwd = np.array([r.fwd_ret for r in ev])
    cost = np.array([r.forecast.spread / r.forecast.base_close
                     if r.forecast.spread is not None else np.nan for r in ev])
    mask = ~np.isnan(cost)
    if mask.any():
        out["trading_rows_with_spread"] = int(mask.sum())
        out["trading_gross"] = trading_result(pred[mask], fwd[mask], cost[mask], 0.0)
        out["trading_net_1x"] = trading_result(pred[mask], fwd[mask], cost[mask], 1.0)
    return out


def truth_summary(symbol="frxEURUSD"):
    mvs = ModelVersion.objects.filter(forecasts__symbol=symbol).distinct()
    return {
        "symbol": symbol,
        "models": [_model_summary(mv, symbol) for mv in mvs],
        "note": ("Forecasts are direction probabilities over each model's horizon. "
                 "Baselines are the sign of the last return and always-flat. A verdict "
                 "needs enough evaluated forecasts, and overlapping horizons make the "
                 "intervals optimistic."),
    }


def recent_forecasts(symbol, limit=30):
    rows = (Forecast.objects.filter(symbol=symbol)
            .select_related("model_version", "result").order_by("-base_time", "-pk")[:limit])
    out = []
    for f in rows:
        r = getattr(f, "result", None)
        out.append({
            "base_time": f.base_time, "model": f"v{f.model_version.version} {f.model_version.algorithm}",
            "mode": f.mode, "timeframe": f.timeframe, "horizon": f.horizon,
            "predicted": f.predicted, "confidence": round(f.confidence, 3),
            "status": r.status if r else "pending",
            "actual": r.actual if r else None, "correct": r.correct if r else None,
            "reason": r.reason if r else "",
        })
    return out

def vol_truth_summary(symbol="frxEURUSD"):
    out = []
    for mv in ModelVersion.objects.filter(volforecasts__symbol=symbol).distinct():
        fs = VolForecast.objects.filter(model_version=mv, symbol=symbol)
        total = fs.count()
        results = list(VolForecastResult.objects.filter(
            forecast__model_version=mv, forecast__symbol=symbol))
        ev = [r for r in results if r.status == "evaluated"]
        d = {"model": f"{mv.name} v{mv.version}", "model_id": mv.pk, "stage": mv.stage,
             "forecasts": total, "evaluated": len(ev), "void": len(results) - len(ev),
             "pending": total - len(results), "min_for_verdict": MIN_LIVE_EVAL,
             "enough_evidence": len(ev) >= MIN_LIVE_EVAL,
             "by_mode": {m: fs.filter(mode=m).count() for m in ("production", "research")}}
        if ev:
            inside = sum(1 for r in ev if r.inside_interval)
            pm = float(np.mean([r.pinball_model for r in ev]))
            pb = float(np.mean([r.pinball_baseline for r in ev]))
            skill = (1 - pm / pb) if pb > 0 else None
            if len(ev) < MIN_LIVE_EVAL or skill is None:
                verdict_ = "too_few_evaluated_forecasts"
            else:
                verdict_ = ("better_than_baseline" if skill >= 0.02
                            else "worse_than_baseline" if skill <= -0.02
                            else "not_distinguishable_from_baseline")
            d.update({
                "coverage_80": round(inside / len(ev), 4),
                "coverage_ci": wilson(inside, len(ev)),
                "mean_pinball_model": round(pm, 5), "mean_pinball_baseline": round(pb, 5),
                "skill": None if skill is None else round(skill, 4),
                "mae_model": round(float(np.mean([r.abs_err_model for r in ev])), 4),
                "mae_baseline": round(float(np.mean([r.abs_err_baseline for r in ev])), 4),
                "verdict": verdict_})
        out.append(d)
    return out


def recent_vol_forecasts(symbol, limit=30):
    rows = (VolForecast.objects.filter(symbol=symbol)
            .select_related("model_version", "result").order_by("-base_time", "-pk")[:limit])
    out = []
    for f in rows:
        r = getattr(f, "result", None)
        out.append({
            "base_time": f.base_time, "model": f"v{f.model_version.version}",
            "mode": f.mode, "timeframe": f.timeframe, "horizon": f.horizon,
            "q10": round(f.q10, 2), "q50": round(f.q50, 2), "q90": round(f.q90, 2),
            "status": r.status if r else "pending",
            "actual": round(r.actual_ratio, 2) if r and r.actual_ratio is not None else None,
            "inside": r.inside_interval if r else None,
            "reason": r.reason if r else ""})
    return out

def _ohlc_pool(dets):
    pm = sum(sum(x["pinball"][t][0] for t in TARGETS) for x in dets)
    pb = sum(sum(x["pinball"][t][1] for t in TARGETS) for x in dets)
    return pm, pb


def ohlc_summary(symbol="frxEURUSD"):
    out = []
    for mv in ModelVersion.objects.filter(ohlcforecasts__symbol=symbol).distinct():
        nh = mv.dataset.horizon
        fs = OhlcForecast.objects.filter(model_version=mv, symbol=symbol)
        total = fs.count()
        res = list(OhlcHorizonResult.objects.filter(
            forecast__model_version=mv, forecast__symbol=symbol))
        ev = [r for r in res if r.status == "evaluated"]
        d = {"model": f"{mv.name} v{mv.version}", "model_id": mv.pk, "stage": mv.stage,
             "horizons": nh, "forecasts": total, "evaluated": len(ev),
             "void": len(res) - len(ev), "pending": total * nh - len(res),
             "min_for_verdict": MIN_LIVE_EVAL,
             "by_mode": {m: fs.filter(mode=m).count() for m in ("production", "research")},
             "overall": None}
        by_h = {}
        for r in ev:
            by_h.setdefault(r.h, []).append(r.detail)
        rows = []
        for h in range(1, nh + 1):
            dets = by_h.get(h, [])
            n = len(dets)
            row = {"h": h, "n": n}
            if n:
                pm, pb = _ohlc_pool(dets)
                dd = [x["direction_correct"] for x in dets if x["direction_correct"] is not None]
                k = sum(1 for v in dd if v)
                row.update({
                    "coverage": {t: round(sum(1 for x in dets if x["inside"][t]) / n, 4)
                                 for t in TARGETS},
                    "skill": round(1 - pm / pb, 4) if pb > 0 else None,
                    "direction": {"n": len(dd), "accuracy": round(k / len(dd), 4) if dd else None,
                                  "ci": wilson(k, len(dd))},
                    "mae_pips": round(sum(abs(x["error_close_pips"]) for x in dets) / n, 2)})
            rows.append(row)
        d["by_horizon"] = rows
        alld = [x for v in by_h.values() for x in v]
        if alld:
            n = len(alld)
            pm, pb = _ohlc_pool(alld)
            skill = (1 - pm / pb) if pb > 0 else None
            enough = all(r["n"] >= MIN_LIVE_EVAL for r in rows)
            if not enough or skill is None:
                verdict_ = "too_few_evaluated_forecasts"
            else:
                verdict_ = ("better_than_baseline" if skill >= 0.02
                            else "worse_than_baseline" if skill <= -0.02
                            else "not_distinguishable_from_baseline")
            errs = np.array([x["z_err_close"] for x in alld])
            edges = [-np.inf] + ERR_EDGES + [np.inf]
            counts, _ = np.histogram(errs, bins=edges)
            labels = (["below -2"] + [f"{a} to {b}" for a, b in zip(ERR_EDGES[:-1], ERR_EDGES[1:])]
                      + ["above 2"])
            d["overall"] = {
                "skill": None if skill is None else round(skill, 4), "verdict": verdict_,
                "coverage": {t: round(sum(1 for x in alld if x["inside"][t]) / n, 4)
                             for t in TARGETS},
                "open_mae_pips": round(sum(abs(x["open_error_pips"]) for x in alld) / n, 2),
                "open_persist_mae_pips": round(
                    sum(abs(x["open_persist_error_pips"]) for x in alld) / n, 2),
                "error_distribution": [{"bin": b, "count": int(c), "share": round(c / n, 4)}
                                       for b, c in zip(labels, counts)]}
        d["enough_evidence"] = bool(alld) and all(r["n"] >= MIN_LIVE_EVAL for r in rows)
        out.append(d)
    return out


def ohlc_recent(symbol, limit=12):
    fs = (OhlcForecast.objects.filter(symbol=symbol).select_related("model_version")
          .prefetch_related("results").order_by("-base_time", "-pk")[:limit])
    out = []
    for f in fs:
        step = STEP[f.timeframe]
        by_h = {r.h: r for r in f.results.all()}
        rows = []
        for p in to_prices(f.base_close, f.atr_base, f.horizons):
            r = by_h.get(p["h"])
            ok = r is not None and r.status == "evaluated"
            rows.append({**p, "nominal_time": f.base_time + step * p["h"],
                         "status": r.status if r else "pending", "reason": r.reason if r else "",
                         "actual": r.detail["actual"] if ok else None,
                         "inside": r.detail["inside"] if ok else None})
        out.append({"id": f.pk, "base_time": f.base_time, "base_close": f.base_close,
                    "atr": f.atr_base, "timeframe": f.timeframe, "mode": f.mode,
                    "model": f"v{f.model_version.version}", "created_at": f.created_at.isoformat(),
                    "rows": rows})
    return out


def ohlc_overlay_data(symbol, timeframe, now_epoch=None):
    now = int(now_epoch or time.time())
    f = (OhlcForecast.objects.filter(symbol=symbol, timeframe=timeframe)
         .select_related("model_version").order_by("-base_time", "mode", "-pk").first())
    if f is None:
        return {"available": False, "reason": "No OHLC forecasts for this timeframe."}
    step = STEP[timeframe]
    age = now - (f.base_time + step)
    if age > 3 * step:
        return {"available": False,
                "reason": f"The latest forecast is {round(age / 60)} min old."}
    pts = [{"time": f.base_time, "close": f.base_close, "lo": f.base_close, "hi": f.base_close}]
    for p in to_prices(f.base_close, f.atr_base, f.horizons):
        pts.append({"time": f.base_time + step * p["h"], "close": p["close"],
                    "lo": p["close_band"][0], "hi": p["close_band"][1]})
    return {"available": True, "mode": f.mode, "model": f"v{f.model_version.version}",
            "base_time": f.base_time, "age_seconds": age, "points": pts}

