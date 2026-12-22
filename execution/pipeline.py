import time
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from central_ai.state import set_state
from central_ai.telemetry import log_engine
from risk.engine import Proposal
from risk.service import evaluate

from .models import ExecutionSettings, TradeRequest
from .service import ORIGIN_AUTO, record, run_execution


def _preview(v):
    return {"volume": v.volume, "entry_reference": v.entry_reference,
            "stop_loss": v.stop_loss, "take_profit": v.take_profit,
            "risk_money": v.risk_money, "risk_pct": v.risk_pct,
            "adjustments": v.adjustments}


def submit_decision(decision, now=None):
    """Send a BUY or SELL recommendation to the risk engine and then, depending
    on the owner's mode, to the owner queue or the paper broker. Paper only."""
    now = now or timezone.now()
    s = ExecutionSettings.get()
    if s.mode == "off" or decision.action not in ("BUY", "SELL"):
        return None
    if TradeRequest.objects.filter(decision_id=decision.decision_id).exists():
        return None
    side = decision.action.lower()
    base = dict(decision_id=decision.decision_id, symbol=decision.symbol, side=side,
                timeframe=decision.timeframe, strategy=decision.strategy, mode=s.mode,
                explanation=decision.explanation)
    label = f"{decision.action} {decision.timeframe}"
    started = time.monotonic()
    set_state("WAITING_FOR_RISK_APPROVAL", "Risk engine is assessing the proposal")

    if s.mode == "auto_paper":
        used = TradeRequest.objects.filter(
            mode="auto_paper", status="executed",
            created_at__gte=now - timedelta(hours=1)).count()
        if used >= s.max_auto_orders_per_hour:
            req = TradeRequest.objects.create(
                **base, status="rate_limited",
                detail=f"{used} automatic orders in the last hour, limit "
                       f"{s.max_auto_orders_per_hour}.")
            record("rate_limited", req.detail, req)
            log_engine("risk", f"{label}: not assessed, hourly order cap reached", started)
            set_state("MONITORING", "Hourly automatic order cap reached")
            return req

    gate = s.mode == "auto_paper"
    verdict = evaluate(
        Proposal(symbol=decision.symbol, side=side, timeframe=decision.timeframe,
                 origin=ORIGIN_AUTO, is_paper=True, strategy=decision.strategy,
                 decision_id=decision.decision_id),
        now, purpose="gate" if gate else "preview")
    log_engine("risk", f"{label}: {'approved' if verdict.approved else 'rejected'}", started)
    vkey = {"verdict_id" if gate else "preview_verdict_id": verdict.verdict_id}

    if not verdict.approved:
        req = TradeRequest.objects.create(
            **base, status="risk_rejected", detail="; ".join(verdict.reasons)[:300], **vkey)
        record("risk_rejected", req.detail, req, verdict_id=verdict.verdict_id)
        set_state("MONITORING", "Risk engine rejected the proposal")
        return req

    if s.mode == "approval":
        req = TradeRequest.objects.create(
            **base, status="pending_owner", preview=_preview(verdict), **vkey,
            expires_at=now + timedelta(minutes=s.approval_window_minutes),
            detail="Waiting for the owner.")
        record("queued_for_owner", f"{label} passed the risk check and awaits the owner.",
               req, verdict_id=verdict.verdict_id)
        set_state("WAITING_FOR_OWNER_APPROVAL", f"Request {req.pk} queued for the owner")
        set_state("MONITORING", "Request queued; the cycle keeps running")
        return req

    set_state("EXECUTING", "Placing the risk-approved paper order")
    started = time.monotonic()
    with transaction.atomic():
        req = TradeRequest.objects.create(**base, status="executing", **vkey)
        run_execution(req, verdict, None, ORIGIN_AUTO, now)
    ok = req.status == "executed"
    log_engine("execution", req.detail, started, ok=ok)
    if ok:
        set_state("MONITORING_POSITION", "Position is under stop-loss and take-profit monitoring")
    set_state("MONITORING", "Execution finished")
    return req