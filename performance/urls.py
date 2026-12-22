from django.urls import path

from . import views

urlpatterns = [
    path("performance/", views.page),
    path("api/performance/report/", views.report),
    path("api/performance/retrain/", views.retrain_runs),
]