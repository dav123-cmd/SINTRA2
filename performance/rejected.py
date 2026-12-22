from django.db import IntegrityError, transaction
from django.db.models import Q

from central_ai.models import Decision
from execution.models import TradeRequest
from intelligence.scanner import STEP
from market_data.models import Candle
from risk.service import get_settings as risk_settings

from .counterfactual import CF_HORIZON, has_gap, simulate
from .models import CounterfactualResult

CATEGORY_BY_STATUS = {
    "risk_rejected": "risk_rejected", "rejected_by_owner": "owner_rejected",
    "expired": "owner_expired", "rate_limited": "rate_limited",
    "cancelled": "cancelled", "failed": "execution_failed",
}
IN_FLIGHT = ("executed", "pending_owner", "executing")
VOID_AFTER_EXTRA = 3  # candles of slack for the builder to store later candles


def ready_queryset(now_epoch):
    """Decisions whose forward window has fully passed and that have no result yet."""
    ready = Q()
    for tf, step in STEP.items():
        ready |= Q(timeframe=tf, base_time__lte=now_epoch - (CF_HORIZON + 1) * step)
    return (Decision.objects.filter(ready, counterfactual__isnull=True)
            .filter(Q(action__in=["BUY", "SELL"])
                    | Q(action="HOLD", direction__in=["bullish", "bearish"]))
            .exclude(decision_id__in=TradeRequest.objects
                     .filter(status__in=IN_FLIGHT).values("decision_id")))


def classify(decision, req):
    if decision.action in ("BUY", "SELL"):
        side = decision.action.lower()
        if req is None:
            return "not_sent", side
        cat = CATEGORY_BY_STATUS.get(req.status)
        return (cat, side) if cat else (None, None)
    side = {"bullish": "buy", "bearish": "sell"}.get(decision.direction)
    return ("held", side) if side else (None, None)


def _store(**kw):
    try:
        with transaction.atomic():
            CounterfactualResult.objects.create(**kw)
        return True
    except IntegrityError:
        return False  # another process stored it first


def evaluate_counterfactuals(now, limit=300):
    now_epoch = now.timestamp()
    rs = risk_settings()
    stop_mult, rr = rs.stop_atr_multiple, rs.reward_risk
    decisions = list(ready_queryset(now_epoch).order_by("created_at")[:limit])
    reqs = {r.decision_id: r for r in TradeRequest.objects.filter(
        decision_id__in=[d.decision_id for d in decisions])}
    out = {"resolved": 0, "void": 0, "waiting": 0}
    for d in decisions:
        cat, side = classify(d, reqs.get(d.decision_id))
        if cat is None:
            continue
        base = dict(decision=d, category=cat, side=side, symbol=d.symbol,
                    timeframe=d.timeframe, strategy=d.strategy, regime=d.regime,
                    horizon=CF_HORIZON, stop_mult=stop_mult, rr=rr)
        analysis = (d.evidence or {}).get("analysis") or {}
        available = bool(analysis.get("available"))
        atr = (analysis.get("indicators") or {}).get("atr_14") if available else None
        entry, source = (d.ask if side == "buy" else d.bid), "quote"
        if entry is None:
            entry, source = (analysis.get("close") if available else None), "analysis_close"
        if not atr or atr <= 0 or entry is None:
            if _store(**base, status="void",
                      reason="No ATR or entry price in the decision's evidence."):
                out["void"] += 1
            continue
        step = STEP[d.timeframe]
        rows = list(Candle.objects.filter(
            symbol=d.symbol, timeframe=d.timeframe, open_time__gt=d.base_time)
            .order_by("open_time").values("open_time", "high", "low", "close")[:CF_HORIZON])
        candles = [{"open_time": r["open_time"], "high": float(r["high"]),
                    "low": float(r["low"]), "close": float(r["close"])} for r in rows]
        if len(candles) < CF_HORIZON:
            if now_epoch > d.base_time + (CF_HORIZON + VOID_AFTER_EXTRA) * step:
                if _store(**base, status="void", reason="Not enough later candles were stored."):
                    out["void"] += 1
            else:
                out["waiting"] += 1
            continue
        if has_gap(d.base_time, candles, step):
            if _store(**base, status="void", reason="Data gap after the decision."):
                out["void"] += 1
            continue
        sim = simulate(side, float(entry), float(atr), candles, stop_mult, rr, CF_HORIZON)
        if _store(**base, status="resolved", entry=float(entry), entry_source=source,
                  atr=float(atr), stop=sim["stop"], target=sim["target"],
                  outcome=sim["outcome"], r=sim["r"], candles_to_exit=sim["candles"],
                  ambiguous=sim["ambiguous"]):
            out["resolved"] += 1
    return out