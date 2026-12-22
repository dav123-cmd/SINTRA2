from django.db import transaction
from django.utils import timezone

from core.logging_utils import get_logger
from core.models import SystemControl

from .models import AIState, StateTransition

log = get_logger("state")

STATES = [
    "INITIALIZING", "CONNECTING", "MONITORING", "SCANNING", "ANALYSING",
    "PREDICTING", "EVALUATING", "WAITING_FOR_RISK_APPROVAL",
    "WAITING_FOR_OWNER_APPROVAL", "EXECUTING", "MONITORING_POSITION",
    "LEARNING_FROM_RESULTS", "IDLE", "ERROR", "EMERGENCY_STOP",
]
PENDING_STATES = [ ]
REACHABLE_STATES = [s for s in STATES if s not in PENDING_STATES]
ALWAYS = {"ERROR", "EMERGENCY_STOP"}
ALLOWED = {
    "INITIALIZING": {"CONNECTING"},
    "CONNECTING": {"MONITORING", "IDLE"},
    "MONITORING": {"SCANNING", "IDLE", "LEARNING_FROM_RESULTS"},
    "IDLE": {"SCANNING", "MONITORING", "CONNECTING", "LEARNING_FROM_RESULTS"},
    "SCANNING": {"ANALYSING", "MONITORING"},
    "ANALYSING": {"PREDICTING"},
    "PREDICTING": {"EVALUATING"},
    "EVALUATING": {"MONITORING", "IDLE", "WAITING_FOR_RISK_APPROVAL"},
    "WAITING_FOR_RISK_APPROVAL": {"WAITING_FOR_OWNER_APPROVAL", "EXECUTING", "MONITORING"},
    "WAITING_FOR_OWNER_APPROVAL": {"EXECUTING", "MONITORING"},
    "EXECUTING": {"MONITORING_POSITION","MONITORING"},
    "MONITORING_POSITION": {"LEARNING_FROM_RESULTS", "MONITORING"},
    "LEARNING_FROM_RESULTS": {"MONITORING", "IDLE"},
    "ERROR": {"INITIALIZING"},
    "EMERGENCY_STOP": {"INITIALIZING"},
}


class StateError(Exception):
    pass


def set_state(to, reason=""):
    if to not in STATES:
        raise StateError(f"Unknown state: {to}")
    reason = (reason or "")[:300]
    with transaction.atomic():
        AIState.get()
        s = AIState.objects.select_for_update().get(pk=1)
        frm = s.state
        if to == frm:
            if reason and s.detail != reason:
                s.detail = reason
                s.save()
            return s
        if frm == "EMERGENCY_STOP":
            if to != "INITIALIZING":
                raise StateError("Emergency stop can only be left through INITIALIZING.")
            if SystemControl.get().emergency_stop:
                raise StateError("Emergency stop is still active.")
        elif to not in ALWAYS and to not in ALLOWED.get(frm, set()):
            allowed = ", ".join(sorted(ALLOWED.get(frm, set()))) or "none"
            raise StateError(f"Cannot move from {frm} to {to}. Allowed: {allowed}.")
        s.state, s.detail, s.since = to, reason, timezone.now()
        s.save()
        StateTransition.objects.create(from_state=frm, to_state=to, reason=reason)
        log.info("state transition", extra={"fields": {"from": frm, "to": to, "reason": reason}})
    return s