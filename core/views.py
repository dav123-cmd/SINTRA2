from django.shortcuts import render

# Create your views here.
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .health import run_health


@login_required
def health_page(request):
    return render(request, "core/health.html")


@api_view(["GET"])
def health_api(request):
    return Response(run_health())