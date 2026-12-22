from django.contrib import admin

# Register your models here.
from django.contrib import admin

from .models import CounterfactualResult, PerformanceSnapshot,RetrainRun


class ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CounterfactualResult)
class CounterfactualAdmin(ReadOnly):
    list_display = ("evaluated_at", "category", "side", "timeframe", "status", "outcome", "r")
    list_filter = ("category", "status", "outcome")


@admin.register(PerformanceSnapshot)
class SnapshotAdmin(ReadOnly):
    list_display = ("created_at", "trades_closed", "cf_resolved", "forecasts_evaluated")

@admin.register(RetrainRun)
class RetrainRunAdmin(ReadOnly):
    list_display = ("created_at", "incumbent", "challenger", "status", "recommendation")
    list_filter = ("status", "recommendation")