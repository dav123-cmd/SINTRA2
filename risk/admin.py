from django.contrib import admin

# Register your models here.
from django.contrib import admin

from .models import ApprovalUse, RiskSettings, RiskSettingsChange, RiskVerdict


class ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(RiskSettings)
class RiskSettingsAdmin(ReadOnly):
    list_display = ("risk_per_trade_pct", "max_open_positions", "max_daily_loss_pct", "updated_at")


@admin.register(RiskSettingsChange)
class RiskSettingsChangeAdmin(ReadOnly):
    list_display = ("created_at", "field", "old_value", "new_value", "actor", "note")


@admin.register(RiskVerdict)
class RiskVerdictAdmin(ReadOnly):
    list_display = ("created_at", "symbol", "side", "timeframe", "origin", "approved", "volume")
    list_filter = ("approved", "origin", "is_paper")


@admin.register(ApprovalUse)
class ApprovalUseAdmin(ReadOnly):
    list_display = ("used_at", "verdict", "reference")