from datetime import timedelta

from django.utils import timezone

from accounts.models import AuditLog
from intelligence.scanner import STEP
from market_data.models import Candle
from ml_lab.challenge import compare_direction, compare_volatility, split_window
from ml_lab.features import FEATURE_COLUMNS
from ml_lab.pipeline import (build_dataset_version, row_costs, run_direction_experiment,
                             run_volatility_experiment)
from ml_lab.registry import (VOL_ALGO, load_version, read_dataset, register_version,
                             register_volatility_version, validation_checks)

from .models import PerformanceSnapshot, RetrainRun

COOLDOWN_DAYS = 7
MIN_NEW_CANDLES = 600   # conventions, not tested values
NEW_DATA_SHARE = 0.25
SUPPORTED = ("logistic_regression", "gradient_boosting", VOL_ALGO)
TEXT = {
    "propose_replacement": "The challenger beat the incumbent on the fresh window and passes "
                           "every validation check. The owner decides whether to promote it.",
    "blocked_validation": "The challenger beat the incumbent on the fresh window but fails "
                          "validation checks, so it cannot be promoted yet.",
    "keep_incumbent": "The challenger did not clearly beat the incumbent. Keep the incumbent.",
    "insufficient_data": "There is not enough fresh data to compare yet.",
}


class RetrainError(Exception):
    pass


def label(mv):
    return f"{mv.name} v{mv.version}"


def retrain_due(incumbent, now=None):
    now = now or timezone.now()
    last = RetrainRun.objects.filter(incumbent=incumbent, status="completed").first()
    if last and now - last.created_at < timedelta(days=COOLDOWN_DAYS):
        return False, (f"Cooldown: the last retrain run for this model was "
                       f"{(now - last.created_at).days} day(s) ago.")
    snap = PerformanceSnapshot.objects.first()
    if snap:
        for f in snap.report.get("findings", []):
            if (f.get("kind") == "model" and f.get("subject") == label(incumbent)
                    and f.get("severity") == "warning"):
                return True, "Performance finding: " + f["message"][:150]
    dv = incumbent.dataset
    n = Candle.objects.filter(symbol=dv.symbol, timeframe=dv.timeframe,
                              open_time__gt=incumbent.fit_last_time).count()
    share = n / max(incumbent.fit_rows, 1)
    if n >= MIN_NEW_CANDLES and share >= NEW_DATA_SHARE:
        return True, (f"{n} new candles since the model was fitted "
                      f"({share * 100:.0f}% of its training rows).")
    return False, (f"Not due: {n} new candles since fitting ({share * 100:.0f}%) "
                   "and no model warning.")


def recommend(comparison, checks):
    if comparison.get("status") != "compared":
        return "insufficient_data"
    if comparison.get("verdict") != "challenger_better":
        return "keep_incumbent"
    return "propose_replacement" if all(c["passed"] for c in checks) else "blocked_validation"


def run_retrain(incumbent, now=None, trigger="manual", seed=7):
    now = now or timezone.now()
    if incumbent.stage == "retired":
        raise RetrainError("The incumbent is retired.")
    if incumbent.algorithm not in SUPPORTED:
        raise RetrainError(f"Unsupported algorithm: {incumbent.algorithm}.")
    vol = incumbent.algorithm == VOL_ALGO
    old = incumbent.dataset
    dv = challenger = None
    comparison, checks, recommendation = {}, [], ""
    try:
        bundle = load_version(incumbent)
        if list(bundle["features"]) != FEATURE_COLUMNS:
            raise RetrainError("The incumbent's features do not match the current feature code.")
        dv = build_dataset_version(old.symbol, old.timeframe, old.horizon, old.k, now)
        run = (run_volatility_experiment(dv, seed) if vol
               else run_direction_experiment(dv, seed))
        challenger = (register_volatility_version(dv, run) if vol
                      else register_version(dv, run, incumbent.algorithm))
        checks = validation_checks(challenger)
        ds = read_dataset(dv)
        train_idx, test_idx, info = split_window(
            ds, incumbent.fit_last_time, dv.horizon, STEP[dv.timeframe])
        if info["status"] != "ready":
            comparison = info
        elif vol:
            comparison = {**info, **compare_volatility(ds, train_idx, test_idx, bundle, seed),
                          "status": "compared"}
        else:
            cost, _, _ = row_costs(dv, ds)
            comparison = {**info, **compare_direction(
                ds, train_idx, test_idx, bundle, incumbent.algorithm, cost, seed),
                "status": "compared"}
        recommendation = recommend(comparison, checks)
        status = "completed"
        detail = (f"Challenger version {challenger.version} registered as experimental. "
                  + TEXT[recommendation])
    except Exception as exc:
        status = "failed"
        detail = f"{type(exc).__name__}: {exc}"[:500]
    run_row = RetrainRun.objects.create(
        incumbent=incumbent, challenger=challenger, dataset=dv, trigger=trigger[:200],
        status=status, recommendation=recommendation, detail=detail,
        comparison=comparison, validation=checks)
    AuditLog.objects.create(
        user=None, action="retrain_run", target=f"model:{incumbent.pk}",
        metadata={"status": status, "recommendation": recommendation,
                  "challenger": challenger.pk if challenger else None})
    return run_row


def summary_lines(run):
    out = [f"Run {run.pk}: {run.status}. {run.detail}"]
    c = run.comparison or {}
    if run.challenger_id:
        out.append(f"Challenger: model id {run.challenger_id} (experimental), "
                   f"dataset {run.dataset.name}")
    if c.get("status") == "compared":
        out.append(f"Fresh window: {c['fresh_rows']} rows after the incumbent's training data. "
                   f"The challenger recipe was refitted on the {c['train_rows']} rows before it.")
        i, h = c["incumbent"], c["challenger"]
        if c["kind"] == "direction":
            out.append(f"Accuracy: incumbent {i['accuracy']}, challenger {h['accuracy']}. "
                       f"Momentum baseline {c['baselines']['momentum_last']}, "
                       f"always flat {c['baselines']['always_flat']}.")
            out.append("Net expectancy after 1x spread (bp per call): "
                       f"incumbent {i['net_expectancy_bp_1x']}, challenger {h['net_expectancy_bp_1x']}.")
        else:
            out.append(f"Mean pinball loss (lower is better): incumbent {i['mean_pinball']}, "
                       f"challenger {h['mean_pinball']}, hour-of-day baseline "
                       f"{c['baseline']['mean_pinball']}.")
            out.append(f"80% interval hit rate: incumbent {i['coverage_80']}, "
                       f"challenger {h['coverage_80']}.")
        p = c.get("paired")
        if p:
            out.append(f"Paired improvement, positive favours the challenger: {p['mean_diff']} "
                       f"(95% CI {p['ci'][0]} to {p['ci'][1]}) -> {c['verdict']}")
        out.append("Intervals assume independent rows and are optimistic here.")
    elif c.get("status"):
        out.append(f"No comparison: {c.get('reason')}")
    failed = [x for x in run.validation if not x["passed"]]
    if run.validation:
        out.append("Validation checks failing: "
                   + (", ".join(f"{x['name']} ({x['detail']})" for x in failed) if failed else "none"))
    if run.recommendation:
        out.append(f"Recommendation: {run.recommendation}. {TEXT[run.recommendation]}")
    if run.recommendation == "propose_replacement":
        out.append("If you agree, run these yourself. Nothing was promoted:")
        for stage in ("validated", "approved", "production"):
            extra = " --replace" if stage == "production" else ""
            out.append(f"  python manage.py promote_model --id {run.challenger_id} --to {stage} "
                       f'--user YOURNAME --note "your reason"{extra}')
        out.append("(Use --replace only if the incumbent is currently in production.)")
    return out