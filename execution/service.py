from datetime import timedelta  # noqa: F401  (kept for callers that import it here)
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from accounts.models import AuditLog
from brokers.base import TradeBlocked
from brokers.paper import PaperBroker
from core.logging_utils import get_logger
from core.models import SystemControl
from risk.engine import Proposal, slippage_ok
from risk.service import RiskError, consume_approval, evaluate

from .models import (ExecutionEvent, ExecutionSettings, ExecutionSettingsChange,
                     TradeRequest)

log = get_logger("execution")

MODES = ("off", "approval", "auto_paper")
POLICIES = ("hold", "close_all")
BOUNDS = {"approval_window_minutes": (1, 60), "max_auto_orders_per_hour": (1, 10)}
FIELDS = {"mode", "emergency_policy", *BOUNDS}
ORIGIN_AUTO = "sintra_automated"
ORIGIN_OWNER = "owner_approved"
TWO_PLACES = Decimal("0.01")


class ExecError(Exception):
    pass


def get_settings():
    return ExecutionSettings.get()


def settings_dict(s):
    return {k: getattr(s, k) for k in sorted(FIELDS)}


def audit(actor, action, target="", **meta):
    AuditLog.objects.create(
        user=actor if actor is not None and actor.is_authenticated else None,
        action=action, target=target, metadata=meta)


def record(kind, detail, req=None, decision_id="", position=None, **data):
    ev = ExecutionEvent.objects.create(
        request=req, decision_id=(req.decision_id if req else decision_id) or "",
        kind=kind, detail=str(detail)[:300], data=data,
        position_id=position.pk if position is not None else None)
    log.info("execution event", extra={"fields": {"kind": kind, "detail": str(detail)[:300],
                                                  "decision_id": ev.decision_id}})
    return ev


def update_settings(actor, changes, note, confirm_auto=False):
    if not (actor and actor.is_authenticated and actor.is_owner):
        raise ExecError("Only the owner can change execution settings.")
    note = (note or "").strip()
    if not note:
        raise ExecError("A note explaining the change is required.")
    if not changes:
        raise ExecError("No changes given.")
    unknown = [k for k in changes if k not in FIELDS]
    if unknown:
        raise ExecError(f"Unknown setting(s): {', '.join(unknown)}.")
    errors = []
    for k, v in changes.items():
        if k == "mode" and v not in MODES:
            errors.append(f"mode must be one of {', '.join(MODES)}.")
        elif k == "emergency_policy" and v not in POLICIES:
            errors.append(f"emergency_policy must be one of {', '.join(POLICIES)}.")
        elif k in BOUNDS:
            lo, hi = BOUNDS[k]
            if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
                errors.append(f"{k} must be a whole number from {lo} to {hi}.")
    if errors:
        raise ExecError(" ".join(errors))
    if changes.get("mode") == "auto_paper" and not confirm_auto:
        raise ExecError("Automatic paper execution needs explicit confirmation from the owner.")
    with transaction.atomic():
        ExecutionSettings.get()
        s = ExecutionSettings.objects.select_for_update().get(pk=1)
        diff = {k: v for k, v in changes.items() if getattr(s, k) != v}
        for k, v in diff.items():
            ExecutionSettingsChange.objects.create(
                field=k, old_value=str(getattr(s, k)), new_value=str(v),
                actor=actor, note=note[:500])
            setattr(s, k, v)
        s.updated_by = actor
        s.save()
        if diff:
            audit(actor, "execution_settings_changed", "execution_settings",
                  changes={k: str(v) for k, v in diff.items()}, note=note[:500])
    return s


def execute_verdict(verdict, actor, origin, reference="", now=None):
    """Use a risk approval to place the paper order exactly as approved.
    Returns (position, "") or (None, reason). Never raises for expected refusals."""
    vol = Decimal(str(verdict.volume)) if verdict.volume is not None else None
    if (not verdict.approved or vol is None or verdict.stop_loss is None
            or verdict.take_profit is None or verdict.entry_reference is None):
        return None, "The verdict has no complete order terms."
    if vol != vol.quantize(TWO_PLACES):
        return None, f"Approved volume {vol} cannot be stored exactly, so no order was placed."
    try:
        consume_approval(verdict.verdict_id, reference or origin, now)
    except RiskError as exc:
        return None, f"Approval could not be used: {exc}"
    try:
        pos = PaperBroker().submit_market_order(
            actor, verdict.symbol, verdict.side, vol,
            stop_loss=Decimal(str(verdict.stop_loss)),
            take_profit=Decimal(str(verdict.take_profit)),
            origin=origin, reference_price=verdict.entry_reference,
            max_slippage_pips=verdict.max_slippage_pips)
    except TradeBlocked as exc:
        return None, f"Order refused: {exc}"
    return pos, ""


def run_execution(req, verdict, actor, origin, now=None):
    """Execute a gate verdict for a request and record the outcome. The caller
    holds the transaction."""
    pos, err = execute_verdict(verdict, actor, origin, reference=f"request:{req.pk}", now=now)
    req.verdict_id = verdict.verdict_id
    if pos is None:
        req.status = "failed"
        req.detail = err[:300]
        req.save()
        record("execution_failed", err, req, verdict_id=verdict.verdict_id)
        return req
    _, slip = slippage_ok(verdict.symbol, verdict.side, verdict.entry_reference,
                          float(pos.open_price), 1e9)
    req.status = "executed"
    req.position = pos
    req.detail = f"Paper order filled at {pos.open_price}."
    req.save()
    record("executed", req.detail, req, position=pos, paper=True, origin=origin,
           volume=str(pos.volume), entry=str(pos.open_price), stop_loss=str(pos.stop_loss),
           take_profit=str(pos.take_profit), slippage_pips=slip,
           verdict_id=verdict.verdict_id)
    return req


def decide_request(request_id, actor, approve, note="", now=None):
    if not (actor and actor.is_authenticated and actor.is_owner):
        raise ExecError("Only the owner can decide trade requests.")
    now = now or timezone.now()
    note = (note or "").strip()[:300]
    with transaction.atomic():
        try:
            req = TradeRequest.objects.select_for_update().get(pk=request_id)
        except TradeRequest.DoesNotExist:
            raise ExecError("Unknown trade request.")
        if req.status != "pending_owner":
            raise ExecError(f"This request is {req.status.replace('_', ' ')}, not pending.")
        if req.expires_at is not None and req.expires_at <= now:
            req.status = "expired"
            req.detail = "The approval window passed before a decision."
            req.save()
            record("expired", req.detail, req)
            return req
        req.decided_by, req.decided_at, req.decision_note = actor, now, note
        if not approve:
            req.status = "rejected_by_owner"
            req.detail = "Rejected by the owner."
            req.save()
            record("rejected_by_owner", note or req.detail, req)
            audit(actor, "trade_request_rejected", f"request:{req.pk}", note=note)
            return req
        if SystemControl.get().emergency_stop:
            req.status = "cancelled"
            req.detail = "Emergency stop is active."
            req.save()
            record("cancelled", req.detail, req)
            return req
        verdict = evaluate(
            Proposal(symbol=req.symbol, side=req.side, timeframe=req.timeframe,
                     origin=ORIGIN_OWNER, is_paper=True, strategy=req.strategy,
                     decision_id=req.decision_id), now, purpose="gate")
        if not verdict.approved:
            req.status = "risk_rejected"
            req.verdict_id = verdict.verdict_id
            req.detail = "; ".join(verdict.reasons)[:300]
            req.save()
            record("risk_rejected_at_approval", req.detail, req,
                   verdict_id=verdict.verdict_id)
            audit(actor, "trade_request_risk_rejected", f"request:{req.pk}", note=note)
            return req
        record("owner_approved", note or "Approved by the owner; risk passed again.", req,
               verdict_id=verdict.verdict_id)
        run_execution(req, verdict, actor, ORIGIN_OWNER, now)
        audit(actor, "trade_request_approved", f"request:{req.pk}",
              status=req.status, note=note)
        return req


def expire_requests(now=None):
    now = now or timezone.now()
    n = 0
    ids = list(TradeRequest.objects.filter(status="pending_owner", expires_at__lte=now)
               .values_list("pk", flat=True))
    for rid in ids:
        with transaction.atomic():
            req = TradeRequest.objects.select_for_update().get(pk=rid)
            if req.status != "pending_owner":
                continue
            req.status = "expired"
            req.detail = "The approval window passed before a decision."
            req.save()
            record("expired", req.detail, req)
            n += 1
    return n