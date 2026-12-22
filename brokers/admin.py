from django.contrib import admin

# Register your models here.
from django.contrib import admin
from .models import Order, Position

admin.site.register(Order)
admin.site.register(Position)