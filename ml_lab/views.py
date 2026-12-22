from django.shortcuts import render

# Create your views here.
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from rest_framework.decorators import api_view
from rest_framework.response import Response
from terminal.constants import ALLOWED_SYMBOLS, TIMEFRAMES
from .truth import recent_forecasts, truth_summary,vol_truth_summary, recent_vol_forecasts,ohlc_overlay_data,ohlc_summary,ohlc_recent


@login_required
def truth_page(request):
    return render(request, "ml_lab/truth.html")


def _symbol(request):
    s = request.GET.get("symbol", "frxEURUSD")
    return s if s in ALLOWED_SYMBOLS else None


@api_view(["GET"])
def summary(request):
    s = _symbol(request)
    return Response(truth_summary(s)) if s else Response({"error": "Invalid symbol."}, status=400)


@api_view(["GET"])
def recent(request):
    s = _symbol(request)
    return Response(recent_forecasts(s)) if s else Response({"error": "Invalid symbol."}, status=400)
@api_view(["GET"])
def vol_summary(request):
    s = _symbol(request)
    return Response(vol_truth_summary(s)) if s else Response({"error": "Invalid symbol."}, status=400)


@api_view(["GET"])
def vol_recent(request):
    s = _symbol(request)
    return Response(recent_vol_forecasts(s)) if s else Response({"error": "Invalid symbol."}, status=400)

@api_view(["GET"])
def ohlc_sum(request):
    s = _symbol(request)
    return Response(ohlc_summary(s)) if s else Response({"error": "Invalid symbol."}, status=400)


@api_view(["GET"])
def ohlc_rec(request):
    s = _symbol(request)
    return Response(ohlc_recent(s)) if s else Response({"error": "Invalid symbol."}, status=400)


@api_view(["GET"])
def ohlc_over(request):
    s = _symbol(request)
    tf = request.GET.get("timeframe", "M15")
    if not s or tf not in TIMEFRAMES:
        return Response({"error": "Invalid symbol or timeframe."}, status=400)
    return Response(ohlc_overlay_data(s, tf))