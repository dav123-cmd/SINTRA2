from brokers.models import Position
from central_ai.models import Decision
from execution.models import ExecutionEvent, TradeRequest
from risk.engine import CONTRACT_SIZE
from risk.models import RiskVerdict


def closed_trades():
    """One dict per closed paper position, oldest close first."""
    positions = list(Position.objects.filter(
        is_paper=True, status="closed", realized_pnl__isnull=False,
        closed_at__isnull=False).order_by("closed_at", "id"))
    if not positions:
        return []
    ids = [p.pk for p in positions]
    reqs = {r.position_id: r for r in TradeRequest.objects.filter(position_id__in=ids)}
    decisions = {d.decision_id: d for d in Decision.objects.filter(
        decision_id__in=[r.decision_id for r in reqs.values()])}
    verdicts = {v.verdict_id: v for v in RiskVerdict.objects.filter(
        verdict_id__in=[r.verdict_id for r in reqs.values() if r.verdict_id])}
    opens, closes = {}, {}
    for e in ExecutionEvent.objects.filter(
            position_id__in=ids, kind__in=["executed", "closed"]).order_by("id"):
        (opens if e.kind == "executed" else closes)[e.position_id] = e.data
    rows = []
    for p in positions:
        req = reqs.get(p.pk)
        dec = decisions.get(req.decision_id) if req else None
        ver = verdicts.get(req.verdict_id) if req and req.verdict_id else None
        pnl = float(p.realized_pnl)
        risk = ver.risk_money if ver and ver.risk_money else None
        rows.append({
            "position_id": p.pk, "origin": p.origin,
            "source": "brain" if req is not None else "manual",
            "strategy": (dec.strategy or "unspecified") if dec else "manual",
            "timeframe": dec.timeframe if dec else "n/a",
            "regime": (dec.regime or "unknown") if dec else "unknown",
            "side": p.side, "volume": float(p.volume), "pnl": pnl,
            "r": (pnl / risk) if risk else None,
            "slippage_pips": opens.get(p.pk, {}).get("slippage_pips"),
            # Estimated: the spread at decision time times the traded units. Paper fills
            # already include it; this only shows how much of the result it was.
            "spread_cost": (dec.spread * float(p.volume) * CONTRACT_SIZE
                            if dec and dec.spread is not None else None),
            "duration_min": max(0.0, (p.closed_at - p.opened_at).total_seconds() / 60),
            "exit_reason": closes.get(p.pk, {}).get("reason", "manual_close"),
            "closed_at": p.closed_at.timestamp(),
        })
    return rows