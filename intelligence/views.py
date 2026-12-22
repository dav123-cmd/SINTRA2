import pandas as pd
from rest_framework.decorators import api_view
from rest_framework.response import Response
from .mtf import analyse_mtf
from terminal.constants import ALLOWED_SYMBOLS, TIMEFRAMES
from .economic import economic_snapshot
from . import indicators as ind
from .engine import full_snapshot, load_candles, zones_for
from .scanner import REGIMES, SCAN_TIMEFRAMES, scan

def _params(request):
    symbol = request.GET.get("symbol", "frxEURUSD")
    timeframe = request.GET.get("timeframe", "M15")
    if symbol not in ALLOWED_SYMBOLS or timeframe not in TIMEFRAMES:
        return None, None
    return symbol, timeframe


@api_view(["GET"])
def indicators(request):
    symbol, timeframe = _params(request)
    if not symbol:
        return Response({"error": "Invalid symbol or timeframe."}, status=400)
    return Response(full_snapshot(load_candles(symbol, timeframe, 500)))


@api_view(["GET"])
def overlays(request):
    symbol, timeframe = _params(request)
    if not symbol:
        return Response({"error": "Invalid symbol or timeframe."}, status=400)
    try:
        limit = min(int(request.GET.get("limit", 1000)), 2000)
    except ValueError:
        return Response({"error": "Invalid limit."}, status=400)
    df = load_candles(symbol, timeframe, limit)
    if df.empty:
        return Response({"ema_20": [], "ema_50": [], "bb_upper": [], "bb_lower": [], "zones": []})
    close = df["close"]
    bb = ind.bollinger(close)

    def series(s):
        return [{"time": int(t), "value": round(float(v), 6)}
                for t, v in zip(df["open_time"], s) if not pd.isna(v)]

    _, zones = zones_for(df.tail(500))
    return Response({
        "ema_20": series(ind.ema(close, 20)),
        "ema_50": series(ind.ema(close, 50)),
        "bb_upper": series(bb["upper"]),
        "bb_lower": series(bb["lower"]),
        "zones": zones,
    })

@api_view(["GET"])
def mtf(request):
    symbol = request.GET.get("symbol", "frxEURUSD")
    if symbol not in ALLOWED_SYMBOLS:
        return Response({"error": "Invalid symbol."}, status=400)
    return Response(analyse_mtf(symbol))

@api_view(["GET"])
def economic(request):
    symbol = request.GET.get("symbol", "frxEURUSD")
    if symbol not in ALLOWED_SYMBOLS:
        return Response({"error": "Invalid symbol."}, status=400)
    return Response(economic_snapshot(symbol))

@api_view(["GET"])
def scanner_view(request):
    symbol = request.GET.get("symbol", "frxEURUSD")
    if symbol not in ALLOWED_SYMBOLS:
        return Response({"error": "Invalid symbol."}, status=400)
    spec = {
        "timeframe": set(SCAN_TIMEFRAMES), "regime": set(REGIMES.values()),
        "strategy": {"scalping", "day_trading", "swing"},
        "quality": {"high", "medium", "low"}, "volatility": {"low", "normal", "high"},
        "status": {"candidate", "rejected", "no_bias", "no_data"},
        "session": {"Sydney", "Tokyo", "London", "New York"},
        "economic": {"clear", "caution", "blocked", "unknown"},
    }
    chosen = {}
    for name, allowed in spec.items():
        raw = request.GET.get(name)
        if raw:
            vals = set(raw.split(","))
            if not vals <= allowed:
                return Response({"error": f"Invalid {name}."}, status=400)
            chosen[name] = vals
    data = scan(symbol)
    rows = data["results"]
    fields = {"timeframe": "timeframe", "regime": "regime", "strategy": "style_hint",
              "quality": "quality", "volatility": "volatility", "status": "status"}
    for name, field in fields.items():
        if name in chosen:
            rows = [r for r in rows if r[field] in chosen[name]]
    if "session" in chosen and not (set(data["market"]["open_sessions"]) & chosen["session"]):
        rows = []
    if "economic" in chosen and data["economic_risk"] not in chosen["economic"]:
        rows = []
    data["results"] = rows
    data["filters"] = {k: sorted(v) for k, v in chosen.items()}
    return Response(data)