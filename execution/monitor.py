import time

from django.db import transaction

from brokers.base import TradeBlocked
from brokers.models import Position
from brokers.paper import MAX_TICK_AGE_SECONDS, PaperBroker
from core.models import SystemControl
from market_data.models import Tick
from risk.service import get_settings as risk_settings

from .models import ExecutionSettings, TradeRequest
from .service import record


def trigger_for(side, stop_loss, take_profit, bid, ask):
    """Which exit has been hit, if any. Longs exit at the bid, shorts at the ask.
    The stop wins a tie."""
    if side == "buy":
        if stop_loss is not None and bid <= stop_loss:
            return "stop_loss"
        if take_profit is not None and bid >= take_profit:
            return "take_profit"
    else:
        if stop_loss is not None and ask >= stop_loss:
            return "stop_loss"
        if take_profit is not None and ask <= take_profit:
            return "take_profit"
    return None


def _max_age():
    return min(risk_settings().max_tick_age_seconds, MAX_TICK_AGE_SECONDS)


def fresh_tick(symbol, now_epoch, max_age):
    t = Tick.objects.filter(symbol=symbol).order_by("-epoch").first()
    if t is None or now_epoch - t.epoch > max_age:
        return None
    return t


def close_with_reason(position_id, reason, trigger_price=None):
    with transaction.atomic():
        pos = Position.objects.select_for_update().get(pk=position_id)
        if pos.status != Position.Status.OPEN or not pos.is_paper:
            return None
        req = TradeRequest.objects.filter(position=pos).first()
        try:
            closed = PaperBroker().close_position(None, pos)
        except TradeBlocked as exc:
            record("close_failed", f"{reason}: {exc}", req, position=pos, reason=reason)
            return None
        record("closed",
               f"{reason.replace('_', ' ')}: closed at {closed.close_price}, "
               f"P&L {closed.realized_pnl} USD",
               req, position=closed, reason=reason, trigger_price=trigger_price,
               close_price=str(closed.close_price), pnl=str(closed.realized_pnl))
        return closed


def check_positions(now_epoch=None):
    now_epoch = now_epoch or time.time()
    max_age = _max_age()
    out = {"monitored": 0, "closed": 0, "no_price": 0}
    for pos in Position.objects.filter(is_paper=True, status="open"):
        out["monitored"] += 1
        t = fresh_tick(pos.symbol, now_epoch, max_age)
        if t is None:
            out["no_price"] += 1
            continue
        stop = None if pos.stop_loss is None else float(pos.stop_loss)
        target = None if pos.take_profit is None else float(pos.take_profit)
        hit = trigger_for(pos.side, stop, target, float(t.bid), float(t.ask))
        if hit and close_with_reason(pos.pk, hit, stop if hit == "stop_loss" else target):
            out["closed"] += 1
    return out


def emergency_sweep(now_epoch=None):
    """With the emergency stop on: cancel every pending request, then apply the
    owner's position policy. Safe to call repeatedly."""
    out = {"cancelled": 0, "closed": 0, "no_price": 0, "policy": None}
    if not SystemControl.get().emergency_stop:
        return out
    ids = list(TradeRequest.objects.filter(status="pending_owner").values_list("pk", flat=True))
    for rid in ids:
        with transaction.atomic():
            req = TradeRequest.objects.select_for_update().get(pk=rid)
            if req.status != "pending_owner":
                continue
            req.status = "cancelled"
            req.detail = "Emergency stop is active."
            req.save()
            record("cancelled", "Emergency stop cancelled this pending request.", req)
            out["cancelled"] += 1
    out["policy"] = ExecutionSettings.get().emergency_policy
    if out["policy"] == "close_all":
        now_epoch = now_epoch or time.time()
        max_age = _max_age()
        for pos in Position.objects.filter(is_paper=True, status="open"):
            if fresh_tick(pos.symbol, now_epoch, max_age) is None:
                out["no_price"] += 1
                continue
            if close_with_reason(pos.pk, "emergency_close_all"):
                out["closed"] += 1
    return out