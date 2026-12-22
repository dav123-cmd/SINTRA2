from django.urls import re_path

from .consumers import TickConsumer

websocket_urlpatterns = [
    re_path(r"^ws/ticks/(?P<symbol>\w+)/$", TickConsumer.as_asgi()),
]