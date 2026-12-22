from django.contrib import admin

# Register your models here.
from django.contrib import admin
from .models import Tick, Candle, ConnectionEvent

admin.site.register(Tick)
admin.site.register(Candle)
admin.site.register(ConnectionEvent)