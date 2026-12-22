from django.shortcuts import render

# Create your views here.
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.throttling import UserRateThrottle

from core.throttles import ControlThrottle
from accounts.permissions import IsOwner
from brokers.models import Position
from core.models import ServiceStatus

from .models import ExecutionEvent, ExecutionSettings, TradeRequest
from .service import ExecError, decide_request, expire_requests, settings_dict


@api_view(["GET"])
def overview(request):
    now = timezone.now()
    expire_requests(now)
    hb = ServiceStatus.objects.filter(name="execution_monitor").first()
    running = bool(hb and hb.last_heartbeat
                   and (now - hb.last_heartbeat).total_seconds() <= 30)
    return Response({
        "role": request.user.role,
        "settings": settings_dict(ExecutionSettings.get()),
        "monitor": {"running": running, "state": hb.state if hb else "none",
                    "detail": hb.detail if hb else ""},
        "pending": [{
            "id": r.pk, "created_at": r.created_at.isoformat(),
            "expires_at": r.expires_at.isoformat() if r.expires_at else None,
            "symbol": r.symbol, "side": r.side, "timeframe": r.timeframe,
            "strategy": r.strategy, "explanation": r.explanation, "preview": r.preview or {},
        } for r in TradeRequest.objects.filter(status="pending_owner").order_by("created_at")],
        "positions": [{
            "id": p.pk, "side": p.side, "volume": float(p.volume),
            "open_price": str(p.open_price),
            "stop_loss": str(p.stop_loss) if p.stop_loss is not None else None,
            "take_profit": str(p.take_profit) if p.take_profit is not None else None,
            "origin": p.origin,
        } for p in Position.objects.filter(is_paper=True, status="open").order_by("-opened_at")],
        "events": [{"id": e.pk, "time": e.created_at.isoformat(), "kind": e.kind,
                    "detail": e.detail, "decision_id": e.decision_id[:8]}
                   for e in ExecutionEvent.objects.all()[:25]],
    })


@api_view(["POST"])
@permission_classes([IsOwner])
@throttle_classes([UserRateThrottle, ControlThrottle])
def decide(request, pk):
    approve = request.data.get("approve")
    if not isinstance(approve, bool):
        return Response({"error": "approve must be true or false."}, status=400)
    try:
        req = decide_request(pk, request.user, approve, str(request.data.get("note", "")))
    except ExecError as exc:
        return Response({"error": str(exc)}, status=400)
    return Response({"status": req.status, "detail": req.detail})