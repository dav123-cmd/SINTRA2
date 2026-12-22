from django.conf import settings

from accounts.models import AuditLog
from core.models import SystemControl

from .base import TradeBlocked

MAX_LOTS = 1  # hard ceiling for now; the risk engine will replace this in Phase 5


def audit(user, action, target="", **meta):
    AuditLog.objects.create(
        user=user if user and user.is_authenticated else None,
        action=action, target=target, metadata=meta,
    )


def check_can_trade(user, is_paper, volume):
    ctrl = SystemControl.get()
    if ctrl.emergency_stop:
        raise TradeBlocked("Emergency stop is active.")
    if volume <= 0 or volume > MAX_LOTS:
        raise TradeBlocked(f"Volume must be above 0 and at most {MAX_LOTS} lot.")
    if not is_paper:
        if not settings.LIVE_TRADING_ENABLED:
            raise TradeBlocked("Live trading is disabled in the environment.")
        if not ctrl.live_trading_authorised:
            raise TradeBlocked("Owner has not authorised live trading.")
        if not (user and user.is_authenticated and user.is_owner):
            raise TradeBlocked("Only the owner can place live orders.")