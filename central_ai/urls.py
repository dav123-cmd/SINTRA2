from django.urls import path

from . import views

urlpatterns = [
    path("brain/", views.brain_page),
    path("api/ai/state/", views.state),
    path("api/ai/overview/", views.overview),
    path("api/ai/engines/", views.engines),
    path("api/ai/decisions/", views.decisions),
    path("api/ai/decisions/<str:decision_id>/", views.decision_detail),
]