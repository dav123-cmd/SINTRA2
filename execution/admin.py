from django.contrib import admin

# Register your models here.
from django.contrib import admin

from .models import (ExecutionEvent, ExecutionSettings, ExecutionSettingsChange,
                     TradeRequest)


class ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ExecutionSettings)
class ExecutionSettingsAdmin(ReadOnly):
    list_display = ("mode", "emergency_policy", "approval_window_minutes", "updated_at")


@admin.register(ExecutionSettingsChange)
class ExecutionSettingsChangeAdmin(ReadOnly):
    list_display = ("created_at", "field", "old_value", "new_value", "actor", "note")


@admin.register(TradeRequest)
class TradeRequestAdmin(ReadOnly):
    list_display = ("created_at", "symbol", "side", "timeframe", "mode", "status")
    list_filter = ("status", "mode")


@admin.register(ExecutionEvent)
class ExecutionEventAdmin(ReadOnly):
    list_display = ("created_at", "kind", "detail", "decision_id")
    list_filter = ("kind",)