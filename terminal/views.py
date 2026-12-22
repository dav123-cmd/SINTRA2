from django.shortcuts import render

# Create your views here.
import time
from decimal import Decimal, InvalidOperation

from brokers.base import TradeBlocked
from brokers.models import Origin, Position
from brokers.paper import CONTRACT_SIZE, MAX_TICK_AGE_SECONDS, PaperBroker
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework.response import Response
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.throttling import UserRateThrottle

from core.throttles import ControlThrottle
from accounts.audit import log_action
from accounts.permissions import IsOwner
from core.models import ServiceStatus, SystemControl
from market_data.models import Candle, Tick

from .constants import ALLOWED_SYMBOLS, TIMEFRAMES


@login_required
@ensure_csrf_cookie
def dashboard(request):
    return render(request, "terminal/dashboard.html", {"symbol": "frxEURUSD"})


@api_view(["GET"])
def candles(request):
    symbol = request.GET.get("symbol", "frxEURUSD")
    timeframe = request.GET.get("timeframe", "M15")
    if symbol not in ALLOWED_SYMBOLS or timeframe not in TIMEFRAMES:
        return Response({"error": "Invalid symbol or timeframe."}, status=400)
    try:
        limit = min(int(request.GET.get("limit", 500)), 2000)
    except ValueError:
        return Response({"error": "Invalid limit."}, status=400)
    rows = list(
        Candle.objects.filter(symbol=symbol, timeframe=timeframe)
        .order_by("-open_time")[:limit]
    )
    rows.reverse()
    return Response([
        {"time": c.open_time, "open": float(c.open), "high": float(c.high),
         "low": float(c.low), "close": float(c.close)}
        for c in rows
    ])


@api_view(["GET"])
def status(request):
    ctrl = SystemControl.get()
    tick = Tick.objects.order_by("-epoch").first()
    now = timezone.now()
    services = []
    for s in ServiceStatus.objects.all():
        state = s.state
        # A service that stopped reporting is not "operational".
        if state == "operational" and (
            not s.last_heartbeat or (now - s.last_heartbeat).total_seconds() > 30
        ):
            state = "stale"
        services.append({"name": s.name, "state": state, "detail": s.detail})
    return Response({
        "role": request.user.role,
        "emergency_stop": ctrl.emergency_stop,
        "live_env_enabled": settings.LIVE_TRADING_ENABLED,
        "live_authorised": ctrl.live_trading_authorised,
        "last_tick_age": round(time.time() - tick.epoch, 1) if tick else None,
        "services": services,
    })


@api_view(["POST"])
@permission_classes([IsOwner])
def emergency_stop(request):
    active = request.data.get("active")
    if not isinstance(active, bool):
        return Response({"error": "active must be true or false."}, status=400)
    ctrl = SystemControl.get()
    ctrl.emergency_stop = active
    if active:
        ctrl.live_trading_authorised = False  # stopping revokes live authorisation
    ctrl.changed_by = request.user
    ctrl.save()
    log_action(request, "emergency_stop_on" if active else "emergency_stop_off")
    if active:
        try:
            from execution.monitor import emergency_sweep
            emergency_sweep()
        except Exception:
            pass  # the stop already took effect; the monitor process retries
    return Response({"emergency_stop": ctrl.emergency_stop})

def _dec(value, name, required=False):
    if value in (None, ""):
        if required:
            raise ValueError(f"{name} is required.")
        return None
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{name} must be a number.")
    if d <= 0:
        raise ValueError(f"{name} must be above zero.")
    return d


def _fresh_tick(symbol):
    tick = Tick.objects.filter(symbol=symbol).order_by("-epoch").first()
    if tick and time.time() - tick.epoch <= MAX_TICK_AGE_SECONDS:
        return tick
    return None


def _serialize(p, tick):
    pnl = None
    if p.status == Position.Status.OPEN and tick:
        price = tick.bid if p.side == "buy" else tick.ask
        direction = 1 if p.side == "buy" else -1
        pnl = float((price - p.open_price) * direction * p.volume * CONTRACT_SIZE)
    elif p.status == Position.Status.CLOSED:
        pnl = float(p.realized_pnl) if p.realized_pnl is not None else None
    return {
        "id": p.pk, "symbol": p.symbol, "side": p.side,
        "volume": float(p.volume), "open_price": str(p.open_price),
        "close_price": str(p.close_price) if p.close_price else None,
        "stop_loss": str(p.stop_loss) if p.stop_loss else None,
        "take_profit": str(p.take_profit) if p.take_profit else None,
        "origin": p.origin, "paper": p.is_paper, "pnl": pnl,
        "opened_at": p.opened_at.isoformat(),
    }


@api_view(["GET"])
def positions(request):
    tick = _fresh_tick("frxEURUSD")
    open_qs = Position.objects.filter(is_paper=True, status=Position.Status.OPEN)
    closed_qs = Position.objects.filter(
        is_paper=True, status=Position.Status.CLOSED
    ).order_by("-closed_at")[:15]
    return Response({
        "prices_live": tick is not None,
        "open": [_serialize(p, tick) for p in open_qs.order_by("-opened_at")],
        "closed": [_serialize(p, None) for p in closed_qs],
    })


@api_view(["POST"])
@permission_classes([IsOwner])
@throttle_classes([UserRateThrottle, ControlThrottle])
def paper_order(request):
    symbol = request.data.get("symbol", "frxEURUSD")
    side = request.data.get("side")
    if symbol not in ALLOWED_SYMBOLS:
        return Response({"error": "Unsupported symbol."}, status=400)
    if side not in ("buy", "sell"):
        return Response({"error": "Side must be buy or sell."}, status=400)
    try:
        volume = _dec(request.data.get("volume"), "Lot size", required=True)
        sl = _dec(request.data.get("stop_loss"), "Stop-loss")
        tp = _dec(request.data.get("take_profit"), "Take-profit")
    except ValueError as exc:
        return Response({"error": str(exc)}, status=400)

    tick = _fresh_tick(symbol)
    if tick is None:
        return Response({"error": "No fresh market data; order refused."}, status=400)
    entry = tick.ask if side == "buy" else tick.bid
    if side == "buy" and ((sl and sl >= entry) or (tp and tp <= entry)):
        return Response({"error": "For a buy, stop-loss must be below and take-profit above the price."}, status=400)
    if side == "sell" and ((sl and sl <= entry) or (tp and tp >= entry)):
        return Response({"error": "For a sell, stop-loss must be above and take-profit below the price."}, status=400)

    try:
        pos = PaperBroker().submit_market_order(
            request.user, symbol, side, volume,
            stop_loss=sl, take_profit=tp, origin=Origin.MANUAL,
        )
    except TradeBlocked as exc:
        log_action(request, "paper_order_blocked", symbol, reason=str(exc))
        return Response({"error": str(exc)}, status=400)
    return Response({"position": _serialize(pos, tick)}, status=201)


@api_view(["POST"])
@permission_classes([IsOwner])
@throttle_classes([UserRateThrottle, ControlThrottle])
def close_paper_position(request, pk):
    try:
        pos = Position.objects.get(pk=pk, is_paper=True)
    except Position.DoesNotExist:
        return Response({"error": "Position not found."}, status=404)
    try:
        pos = PaperBroker().close_position(request.user, pos)
    except TradeBlocked as exc:
        return Response({"error": str(exc)}, status=400)
    return Response({"position": _serialize(pos, None)})