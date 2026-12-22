from django.urls import path

from . import views

urlpatterns = [
    path("api/exec/overview/", views.overview),
    path("api/exec/requests/<int:pk>/decide/", views.decide),
]