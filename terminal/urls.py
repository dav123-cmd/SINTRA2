from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("api/candles/", views.candles),
    path("api/status/", views.status),
    path("api/emergency-stop/", views.emergency_stop),
        path("api/positions/", views.positions),
    path("api/paper/order/", views.paper_order),
    path("api/paper/positions/<int:pk>/close/", views.close_paper_position),
]