from django.urls import path

from . import views

urlpatterns = [
    path("truth/", views.truth_page),
    path("api/forecasts/summary/", views.summary),
    path("api/forecasts/recent/", views.recent),
    path("api/forecasts/volatility/summary/", views.vol_summary),
    path("api/forecasts/volatility/recent/", views.vol_recent),
     path("api/forecasts/ohlc/summary/", views.ohlc_sum),
    path("api/forecasts/ohlc/recent/", views.ohlc_rec),
    path("api/forecasts/ohlc/overlay/", views.ohlc_over),
]