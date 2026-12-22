import numpy as np

from ml_lab.evaluate import wilson
from ml_lab.models import ForecastResult, ModelVersion, VolForecastResult

TRENDING_ADX = 25.0
MIN_REGIME_ROWS = 50
MIN_LIVE = 200


def regime_of(adx):
    if adx is None:
        return "unknown"
    return "trending" if adx >= TRENDING_ADX else "ranging"


def _acc(y, pred, mom):
    n = len(y)
    c, b = int((y == pred).sum()), int((y == mom).sum())
    return {"n": n, "accuracy": round(c / n, 4), "ci": wilson(c, n),
            "baseline_accuracy": round(b / n, 4), "baseline_ci": wilson(b, n)}


def direction_models(symbol):
    out = []
    for mv in ModelVersion.objects.filter(forecasts__symbol=symbol).distinct():
        res = list(ForecastResult.objects.filter(
            forecast__model_version=mv, forecast__symbol=symbol,
            status="evaluated").select_related("forecast"))
        entry = {"model_id": mv.pk, "model": f"{mv.name} v{mv.version}", "stage": mv.stage,
                 "walk_forward_accuracy": mv.metrics.get("accuracy"),
                 "evaluated": len(res), "min_for_verdict": MIN_LIVE,
                 "overall": None, "regimes": {}}
        if res:
            y = np.array([r.actual for r in res])
            pred = np.array([r.forecast.predicted for r in res])
            mom = np.array([r.forecast.baseline_momentum for r in res])
            rg = np.array([regime_of(r.forecast.adx_base) for r in res])
            entry["overall"] = _acc(y, pred, mom)
            for name in ("trending", "ranging", "unknown"):
                m = rg == name
                if not m.any():
                    continue
                entry["regimes"][name] = (_acc(y[m], pred[m], mom[m])
                                          if m.sum() >= MIN_REGIME_ROWS
                                          else {"n": int(m.sum()), "note": "too few rows"})
        out.append(entry)
    return out


def _vol_row(rows):
    n = len(rows)
    inside = sum(1 for r in rows if r.inside_interval)
    pm = sum(r.pinball_model for r in rows) / n
    pb = sum(r.pinball_baseline for r in rows) / n
    return {"n": n, "coverage": round(inside / n, 4), "coverage_ci": wilson(inside, n),
            "pinball_model": round(pm, 5), "pinball_baseline": round(pb, 5),
            "skill": round(1 - pm / pb, 4) if pb > 0 else None}


def volatility_models(symbol):
    out = []
    for mv in ModelVersion.objects.filter(volforecasts__symbol=symbol).distinct():
        res = list(VolForecastResult.objects.filter(
            forecast__model_version=mv, forecast__symbol=symbol,
            status="evaluated").select_related("forecast"))
        entry = {"model_id": mv.pk, "model": f"{mv.name} v{mv.version}", "stage": mv.stage,
                 "evaluated": len(res), "min_for_verdict": MIN_LIVE,
                 "overall": None, "regimes": {}}
        if res:
            entry["overall"] = _vol_row(res)
            by = {}
            for r in res:
                by.setdefault(regime_of(r.forecast.adx_base), []).append(r)
            for name, rows in by.items():
                entry["regimes"][name] = (_vol_row(rows) if len(rows) >= MIN_REGIME_ROWS
                                          else {"n": len(rows), "note": "too few rows"})
        out.append(entry)
    return out