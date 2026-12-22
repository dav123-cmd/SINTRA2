from django.urls import path

from . import views

urlpatterns = [
    path("indicators/", views.indicators),
    path("overlays/", views.overlays),
    path("mtf/", views.mtf),
    path("economic/", views.economic),
    path("scanner/", views.scanner_view),
]