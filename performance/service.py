from datetime import timedelta

from django.utils import timezone

from brokers.models import Position
from ml_lab.models import ForecastResult, VolForecastResult

from .counterfactual import CF_HORIZON
from .findings import build_findings
from .models import CounterfactualResult, PerformanceSnapshot
from .models_perf import direction_models, volatility_models
from .outcomes import closed_trades
from .rejected import evaluate_counterfactuals, ready_queryset
from .stats import execution_quality, group, summarize, summarize_cf

SYMBOL = "frxEURUSD"
MIN_INTERVAL = 600     # seconds between snapshots; a convention
KEEP_DAYS = 30
NOTES = [
    "Paper trading only. Fills use real bid and ask, but no commission, swap or live "
    "market impact is modelled.",
    "Verdicts need at least 30 trades (or 30 resolved hypotheticals). Intervals assume "
    "independent observations. Overlapping trades and consecutive decisions violate that, "
    "so treat every interval as optimistic.",
    f"Hypothetical outcomes use the current default stop and target, candle highs and lows "
    f"over {CF_HORIZON} candles, ignore exit spread and slippage, and count a candle that "
    "touches both levels as a stop.",
    "This report measures. It does not retrain models, change strategy rules or relax risk "
    "limits. Findings are recommendations for the owner.",
]
CATEGORIES = ["not_sent", "risk_rejected", "owner_rejected", "owner_expired",
              "rate_limited", "cancelled", "execution_failed", "held"]


def fingerprint(now):
    return {
        "closed": Position.objects.filter(is_paper=True, status="closed",
                                          realized_pnl__isnull=False).count(),
        "forecasts": ForecastResult.objects.filter(status="evaluated").count(),
        "vol_forecasts": VolForecastResult.objects.filter(status="evaluated").count(),
        "cf_ready": ready_queryset(now.timestamp()).count(),
    }


def learning_due(now):
    fp = fingerprint(now)
    last = PerformanceSnapshot.objects.first()
    if last is None:
        return (True, "First performance snapshot") if any(fp.values()) else (False, "")
    if (now - last.created_at).total_seconds() < MIN_INTERVAL:
        return False, ""
    if fp != last.inputs:
        return True, "New results to evaluate"
    return False, ""


def _counterfactual_report():
    rows = list(CounterfactualResult.objects.values(
        "category", "status", "outcome", "r", "strategy", "regime"))
    resolved = [r for r in rows if r["status"] == "resolved"]
    by_cat = {}
    for cat in CATEGORIES:
        res = [r for r in resolved if r["category"] == cat]
        void = sum(1 for r in rows if r["category"] == cat and r["status"] == "void")
        if res or void:
            by_cat[cat] = {**summarize_cf(res), "void": void}
    unsent = [r for r in resolved if r["category"] == "not_sent"]

    def by(key):
        buckets = {}
        for r in unsent:
            buckets.setdefault(r[key] or "unknown", []).append(r)
        return {k: summarize_cf(v) for k, v in sorted(buckets.items())}

    return {"by_category": by_cat, "not_sent_by_strategy": by("strategy"),
            "not_sent_by_regime": by("regime"),
            "resolved": len(resolved), "void": len(rows) - len(resolved)}


def build_report(now):
    trades = closed_trades()
    t = {"overall": summarize(trades),
         "by_strategy": group(trades, lambda r: r["strategy"]),
         "by_regime": group(trades, lambda r: r["regime"]),
         "by_timeframe": group(trades, lambda r: r["timeframe"]),
         "by_origin": group(trades, lambda r: r["origin"]),
         "by_exit": group(trades, lambda r: r["exit_reason"])}
    eq = execution_quality(trades)
    cf = _counterfactual_report()
    dm, vm = direction_models(SYMBOL), volatility_models(SYMBOL)
    return {
        "generated_at": now.isoformat(),
        "evidence": {
            "closed_trades": len(trades),
            "brain_trades": sum(1 for r in trades if r["source"] == "brain"),
            "manual_trades": sum(1 for r in trades if r["source"] == "manual"),
            "counterfactual_resolved": cf["resolved"], "counterfactual_void": cf["void"],
            "direction_forecasts_evaluated": sum(m["evaluated"] for m in dm),
            "volatility_forecasts_evaluated": sum(m["evaluated"] for m in vm)},
        "trades": t, "execution_quality": eq, "counterfactual": cf,
        "models": {"direction": dm, "volatility": vm},
        "findings": build_findings(t, eq, cf, dm, vm),
        "notes": NOTES,
    }


def refresh(now=None):
    now = now or timezone.now()
    for _ in range(20):  # drain the backlog in batches
        r = evaluate_counterfactuals(now)
        if r["resolved"] + r["void"] == 0:
            break
    report = build_report(now)
    ev = report["evidence"]
    return PerformanceSnapshot.objects.create(
        inputs=fingerprint(now), trades_closed=ev["closed_trades"],
        cf_resolved=ev["counterfactual_resolved"],
        forecasts_evaluated=ev["direction_forecasts_evaluated"]
        + ev["volatility_forecasts_evaluated"],
        report=report)


def prune_snapshots(now=None, days=KEEP_DAYS):
    now = now or timezone.now()
    latest = PerformanceSnapshot.objects.first()
    qs = PerformanceSnapshot.objects.filter(created_at__lt=now - timedelta(days=days))
    if latest is not None:
        qs = qs.exclude(pk=latest.pk)
    return qs.delete()[0]