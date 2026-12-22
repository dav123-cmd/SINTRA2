from django.urls import path

from . import views

urlpatterns = [path("api/risk/status/", views.status)]