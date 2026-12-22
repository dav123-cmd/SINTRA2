from django.shortcuts import render

# Create your views here.
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .models import PerformanceSnapshot,RetrainRun
from .service import fingerprint, learning_due


@login_required
def page(request):
    return render(request, "performance/performance.html")


@api_view(["GET"])
def report(request):
    now = timezone.now()
    snap = PerformanceSnapshot.objects.first()
    due, _ = learning_due(now)
    if snap is None:
        return Response({
            "available": False, "refresh_due": due, "pending_work": fingerprint(now),
            "message": "No performance snapshot yet. The Central AI creates one when it sees "
                       "new results, or run: python manage.py refresh_performance"})
    return Response({
        "available": True, "generated_at": snap.created_at.isoformat(),
        "age_seconds": round((now - snap.created_at).total_seconds()),
        "refresh_due": due, "report": snap.report})

@api_view(["GET"])
def retrain_runs(request):
    out = []
    for r in RetrainRun.objects.select_related("incumbent", "challenger")[:10]:
        c = r.comparison or {}
        out.append({
            "id": r.pk, "created_at": r.created_at.isoformat(),
            "incumbent": f"{r.incumbent.name} v{r.incumbent.version}",
            "incumbent_stage": r.incumbent.stage,
            "challenger": f"v{r.challenger.version}" if r.challenger else None,
            "challenger_id": r.challenger_id, "trigger": r.trigger, "status": r.status,
            "recommendation": r.recommendation, "detail": r.detail,
            "fresh_rows": c.get("fresh_rows"), "verdict": c.get("verdict"),
            "paired": c.get("paired"),
            "failed_checks": [x["name"] for x in r.validation if not x["passed"]],
        })
    return Response(out)