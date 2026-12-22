from .models import ExecutionEvent, TradeRequest


def _approval(req):
    if req.mode == "auto_paper":
        return "not_required"
    return {"pending_owner": "waiting_for_owner", "rejected_by_owner": "rejected",
            "expired": "expired", "cancelled": "cancelled"}.get(
        req.status, "approved" if req.decided_by_id else "not_requested")


def lifecycle(decision_id, events=True):
    out = {"request_id": None, "request_status": None, "risk_status": "not_assessed",
           "approval_status": "not_requested", "execution_status": "not_executed",
           "outcome": "none", "position": None, "events": []}
    req = (TradeRequest.objects.select_related("position")
           .filter(decision_id=decision_id).first())
    if req is None:
        return out
    out["request_id"], out["request_status"] = req.pk, req.status
    out["risk_status"] = ("rejected" if req.status == "risk_rejected"
                          else "not_assessed" if req.status == "rate_limited" else "approved")
    out["approval_status"] = _approval(req)
    out["execution_status"] = ("executed_paper" if req.status == "executed"
                               else "failed" if req.status == "failed" else "not_executed")
    pos = req.position
    if pos is not None:
        out["outcome"] = "open" if pos.status == "open" else "closed"
        out["position"] = {
            "id": pos.pk, "side": pos.side, "volume": float(pos.volume),
            "open_price": str(pos.open_price), "stop_loss": str(pos.stop_loss),
            "take_profit": str(pos.take_profit), "status": pos.status, "origin": pos.origin,
            "close_price": str(pos.close_price) if pos.close_price else None,
            "pnl": str(pos.realized_pnl) if pos.realized_pnl is not None else None}
    if events:
        out["events"] = [{"time": e.created_at.isoformat(), "kind": e.kind, "detail": e.detail}
                         for e in ExecutionEvent.objects.filter(decision_id=decision_id)
                         .order_by("id")]
    return out