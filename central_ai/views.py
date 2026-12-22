import time
from datetime import timezone as dt_tz
from execution.trail import lifecycle
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db.models import Sum
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework.decorators import api_view
from rest_framework.response import Response

from brokers.models import Position
from brokers.paper import CONTRACT_SIZE
from core.models import ServiceStatus, SystemControl
from intelligence.scanner import market_sessions
from market_data.models import Tick

from .engines import ENGINES, engine_map
from .models import AIState, Decision, EngineEvent, StateTransition
from .state import PENDING_STATES, REACHABLE_STATES, STATES

SYMBOL = "frxEURUSD"
FEED_MAX_AGE = 30
ACTIONS = {"BUY", "SELL", "HOLD", "NO_TRADE"}


@login_required
@ensure_csrf_cookie
def brain_page(request):
    return render(request, "central_ai/brain.html")


def _brain_running(now):
    hb = ServiceStatus.objects.filter(name="central_ai").first()
    return bool(hb and hb.last_heartbeat
                and (now - hb.last_heartbeat).total_seconds() <= FEED_MAX_AGE)


@api_view(["GET"])
def state(request):
    s = AIState.get()
    return Response({
        "state": s.state, "detail": s.detail, "since": s.since.isoformat(),
        "brain_running": _brain_running(timezone.now()),
        "all_states": STATES, "reachable_now": REACHABLE_STATES,
        "pending_states": PENDING_STATES,
        "transitions": [{"time": t.created_at.isoformat(), "from": t.from_state,
                         "to": t.to_state, "reason": t.reason}
                        for t in StateTransition.objects.order_by("-id")[:12]],
    })


@api_view(["GET"])
def overview(request):
    now = timezone.now()
    ctrl = SystemControl.get()
    sessions, closed = market_sessions(now)
    tick = Tick.objects.filter(symbol=SYMBOL).order_by("-epoch").first()
    age = round(time.time() - tick.epoch, 1) if tick else None
    fresh = tick if tick is not None and age <= FEED_MAX_AGE else None
    md = "no_ticks" if tick is None else "live" if fresh else "stale"

    start = now.astimezone(dt_tz.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    realized = Position.objects.filter(
        is_paper=True, status="closed", closed_at__gte=start
    ).aggregate(s=Sum("realized_pnl"))["s"]
    open_positions = list(Position.objects.filter(is_paper=True, status="open"))
    if not open_positions:
        unrealized, note = 0.0, ""
    elif fresh is not None:
        total = 0
        for p in open_positions:
            price = fresh.bid if p.side == "buy" else fresh.ask
            direction = 1 if p.side == "buy" else -1
            total += (price - p.open_price) * direction * p.volume * CONTRACT_SIZE
        unrealized, note = float(total), "Marked at the latest live bid/ask."
    else:
        unrealized, note = None, "No fresh prices, so open P&L is not calculated."

    ai = AIState.get()
    running = _brain_running(now)
    alerts = []
    if ctrl.emergency_stop:
        alerts.append("Emergency stop is active.")
    for s in ServiceStatus.objects.all():
        stale = not s.last_heartbeat or (now - s.last_heartbeat).total_seconds() > FEED_MAX_AGE
        if s.state in ("degraded", "disconnected"):
            alerts.append(f"{s.name} is {s.state}: {s.detail}")
        elif s.state == "operational" and stale:
            alerts.append(f"{s.name} stopped reporting.")
    if not running:
        alerts.append("Central AI is not running (start run_brain).")
    if ai.state == "ERROR":
        alerts.append(f"Central AI is in ERROR: {ai.detail}")

    mode = ("emergency_stop" if ctrl.emergency_stop
            else "live_authorised" if settings.LIVE_TRADING_ENABLED and ctrl.live_trading_authorised
            else "paper")
    return Response({
        "mode": mode, "emergency_stop": ctrl.emergency_stop, "role": request.user.role,
        "broker": {"state": "none",
                   "detail": "No live broker adapter is implemented yet. Paper trading only."},
        "market_data": {"state": md, "last_tick_age": age},
        "session": {"closed": closed, "open": sessions},
        "account": {"available": False,
                    "reason": "No broker account is connected, so balance, equity and "
                              "margin are unavailable."},
        "paper": {"realized_today": float(realized or 0), "unrealized": unrealized,
                  "unrealized_note": note, "open_positions": len(open_positions)},
        "pending_orders": None, "pending_approvals": None,
        "alerts": alerts, "brain_running": running,
    })


@api_view(["GET"])
def engines(request):
    now = timezone.now()
    last = {e["key"]: EngineEvent.objects.filter(engine=e["key"]).first()
            for e in ENGINES if not e.get("pending")}
    recent = list(EngineEvent.objects.all()[:25])
    return Response({
        "engines": engine_map(last, now),
        "recent": [{"id": e.id, "engine": e.engine, "detail": e.detail, "ok": e.ok,
                    "duration_ms": e.duration_ms, "time": e.created_at.isoformat()}
                   for e in recent],
        "last_event_id": recent[0].id if recent else 0,
    })


@api_view(["GET"])
def decisions(request):
    qs = Decision.objects.all()
    action = request.GET.get("action")
    if action:
        if action not in ACTIONS:
            return Response({"error": "Invalid action."}, status=400)
        qs = qs.filter(action=action)
    try:
        limit = min(int(request.GET.get("limit", 15)), 100)
    except ValueError:
        return Response({"error": "Invalid limit."}, status=400)
    out = []
    for d in qs[:limit]:
        lc = lifecycle(d.decision_id, events=False)
        out.append({
            "id": d.decision_id, "created_at": d.created_at.isoformat(),
            "timeframe": d.timeframe, "action": d.action, "strategy": d.strategy,
            "regime": d.regime, "score": d.score, "quality": d.quality,
            "explanation": d.explanation, "edge_validated": d.edge_validated,
            "recommendation_only": d.recommendation_only, "spread": d.spread,
            "risk_status": lc["risk_status"], "approval_status": lc["approval_status"],
            "execution_status": lc["execution_status"], "outcome": lc["outcome"],
        })
    return Response(out)


@api_view(["GET"])
def decision_detail(request, decision_id):
    d = Decision.objects.filter(decision_id=decision_id).first()
    if d is None:
        return Response({"error": "Not found."}, status=404)
    lc = lifecycle(d.decision_id)
    return Response({
        "id": d.decision_id, "created_at": d.created_at.isoformat(),
        "symbol": d.symbol, "timeframe": d.timeframe, "base_time": d.base_time,
        "bid": d.bid, "ask": d.ask, "spread": d.spread, "regime": d.regime,
        "strategy": d.strategy, "action": d.action, "direction": d.direction,
        "score": d.score, "quality": d.quality, "explanation": d.explanation,
        "reasons": d.reasons, "evidence": d.evidence,
        "edge_validated": d.edge_validated,
        "recommendation_only": lc["execution_status"] != "executed_paper",
        "risk_status": lc["risk_status"], "approval_status": lc["approval_status"],
        "execution_status": lc["execution_status"], "outcome": lc["outcome"],
        "lifecycle": lc,
    })