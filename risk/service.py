import uuid
from datetime import timedelta

from django.conf import settings as dj_settings
from django.db import transaction
from django.utils import timezone

from accounts.models import AuditLog
from core.models import SystemControl

from .context import (build_context, latest_ticks, open_positions, paper_account,
                      pending_approvals)
from .engine import assess, exposure
from .limits import BOOL_FIELDS, DEFAULTS, INT_FIELDS, validate
from .models import (ApprovalUse, RiskSettings, RiskSettingsChange, RiskVerdict)


class RiskError(Exception):
    pass


def get_settings():
    return RiskSettings.get()


def settings_dict(s):
    return {k: getattr(s, k) for k in DEFAULTS}


def _coerce(key, value):
    if key in BOOL_FIELDS:
        if isinstance(value, bool):
            return value
        raise RiskError(f"{key} must be true or false.")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RiskError(f"{key} must be a number.")
    if key in INT_FIELDS:
        if float(value) != int(value):
            raise RiskError(f"{key} must be a whole number.")
        return int(value)
    return float(value)


def update_settings(actor, changes, note):
    if not (actor and actor.is_authenticated and actor.is_owner):
        raise RiskError("Only the owner can change risk settings.")
    note = (note or "").strip()
    if not note:
        raise RiskError("A note explaining the change is required.")
    if not changes:
        raise RiskError("No changes given.")
    unknown = [k for k in changes if k not in DEFAULTS]
    if unknown:
        raise RiskError(f"Unknown setting(s): {', '.join(unknown)}.")
    with transaction.atomic():
        RiskSettings.get()
        s = RiskSettings.objects.select_for_update().get(pk=1)
        new = {k: _coerce(k, v) for k, v in changes.items()}
        merged = {**settings_dict(s), **new}
        errors = validate(merged)
        if errors:
            raise RiskError(" ".join(errors))
        diff = {k: v for k, v in new.items() if getattr(s, k) != v}
        for k, v in diff.items():
            RiskSettingsChange.objects.create(field=k, old_value=str(getattr(s, k)),
                                              new_value=str(v), actor=actor, note=note[:500])
            setattr(s, k, v)
        s.updated_by = actor
        s.save()
        if diff:
            AuditLog.objects.create(user=actor, action="risk_settings_changed",
                                    target="risk_settings",
                                    metadata={"changes": {k: str(v) for k, v in diff.items()},
                                              "note": note[:500]})
    return s


def evaluate(p, now=None, purpose="gate"):
    """Assess one proposal and store the verdict, approved or rejected.
    A 'preview' verdict is kept for the record but can never be used to place an order."""
    if purpose not in ("gate", "preview"):
        raise RiskError("Unknown verdict purpose.")
    now = now or timezone.now()
    with transaction.atomic():
        RiskSettings.get()
        s = RiskSettings.objects.select_for_update().get(pk=1)
        r = assess(p, s, build_context(p, s, now))
        o = r["order"] or {}
        return RiskVerdict.objects.create(
            verdict_id=uuid.uuid4().hex, symbol=p.symbol, side=p.side, timeframe=p.timeframe,
            strategy=p.strategy, origin=p.origin, is_paper=p.is_paper,
            decision_id=p.decision_id, approved=r["approved"], purpose=purpose,
            volume=o.get("volume"), entry_reference=o.get("entry_reference"),
            stop_loss=o.get("stop_loss"), take_profit=o.get("take_profit"),
            risk_money=o.get("risk_money"), risk_pct=o.get("risk_pct"),
            notional=o.get("notional"), max_slippage_pips=o.get("max_slippage_pips"),
            expires_at=((now + timedelta(seconds=s.approval_ttl_seconds))
                        if r["approved"] and purpose == "gate" else None),
            reasons=r["reasons"], checks=r["checks"], adjustments=r["adjustments"],
            details={"snapshot": r["snapshot"], "proposed": r["proposed"],
                     "settings": settings_dict(s)})


def consume_approval(verdict_id, reference="", now=None):
    """The only way an approval can lead to an order: once, before it expires,
    and only while the emergency stop is off."""
    now = now or timezone.now()
    with transaction.atomic():
        try:
            v = RiskVerdict.objects.select_for_update().get(verdict_id=verdict_id)
        except RiskVerdict.DoesNotExist:
            raise RiskError("Unknown risk verdict.")
        if not v.approved:
            raise RiskError("This verdict is a rejection and cannot be used.")


        if v.purpose != "gate":
            raise RiskError("This verdict is a preview and cannot be used to place an order.")
        if v.expires_at is None or v.expires_at <= now:
            raise RiskError("This approval has expired.")
        ctrl = SystemControl.get()
        if ctrl.emergency_stop:
            raise RiskError("Emergency stop is active.")
        if not v.is_paper and not (dj_settings.LIVE_TRADING_ENABLED and ctrl.live_trading_authorised):
            raise RiskError("Live trading is not authorised.")
        if ApprovalUse.objects.filter(verdict=v).exists():
            raise RiskError("This approval has already been used.")
        ApprovalUse.objects.create(verdict=v, reference=reference[:100])
    return v


def monitor(now=None):
    now = now or timezone.now()
    s = get_settings()
    positions = open_positions(True)
    ticks = latest_ticks({x["symbol"] for x in positions} | {"frxEURUSD"}, now.timestamp())
    acct, reason = paper_account(s, now, positions, ticks)
    pending = pending_approvals(True, now)
    out = {
        "mode": "paper", "settings": settings_dict(s), "account": acct,
           "account_reason": reason, "open_positions": len(positions),
           "pending_approvals": len(pending), "utilization": []}
    if acct:
        eq = acct["equity"]
        ex = exposure(eq, positions, pending)
        loss = max(0.0, -(acct["realized_today"] + acct["unrealized"]))
        peak = max(acct["peak_equity"], eq)
        out["unprotected_positions"] = ex["unprotected"]
        out["utilization"] = [
            {"name": "Positions", "value": len(positions) + len(pending),
             "limit": s.max_open_positions, "unit": ""},
            {"name": "Open risk", "value": round(ex["open_risk"] / eq * 100, 2),
             "limit": s.max_total_risk_pct, "unit": "%"},
            {"name": "Leverage", "value": round(ex["notional"] / eq, 2),
             "limit": s.max_leverage, "unit": "x"},
            {"name": "Margin used", "value": round(ex["notional"] / s.account_leverage / eq * 100, 2),
             "limit": s.max_margin_usage_pct, "unit": "%"},
            {"name": "Daily loss", "value": round(loss / acct["start_of_day_equity"] * 100, 2),
             "limit": s.max_daily_loss_pct, "unit": "%"},
            {"name": "Drawdown", "value": round((peak - eq) / peak * 100, 2),
             "limit": s.max_drawdown_pct, "unit": "%"},
        ]
    out["recent"] = [{"id": v.verdict_id, "created_at": v.created_at.isoformat(),
                      "side": v.side, "timeframe": v.timeframe, "origin": v.origin,
                      "approved": v.approved, "volume": v.volume, "reasons": v.reasons,"purpose": v.purpose,}
                     for v in RiskVerdict.objects.all()[:10]]
    return out