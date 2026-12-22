from django.urls import path

from . import views

urlpatterns = [
    path("health/", views.health_page),
    path("api/health/", views.health_api),
]