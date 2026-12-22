
from django.contrib import admin
from .models import DatasetVersion, ExperimentRun, ModelVersion,Forecast, ForecastResult,StageTransition,VolForecast, VolForecastResult,OhlcForecast, OhlcHorizonResult

class ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ModelVersion)
class ModelVersionAdmin(ReadOnly):
    list_display = ("name", "version", "algorithm", "stage", "created_at")
    list_filter = ("stage", "algorithm")


@admin.register(StageTransition)
class StageTransitionAdmin(ReadOnly):
    list_display = ("created_at", "version", "from_stage", "to_stage", "actor")

@admin.register(Forecast)
class ForecastAdmin(ReadOnly):
    list_display = ("base_time", "model_version", "mode", "predicted", "confidence")
    list_filter = ("mode", "timeframe")


@admin.register(ForecastResult)
class ForecastResultAdmin(ReadOnly):
    list_display = ("forecast", "status", "actual", "correct")
    list_filter = ("status",)

@admin.register(VolForecast)
class VolForecastAdmin(ReadOnly):
    list_display = ("base_time", "model_version", "mode", "q10", "q50", "q90")


@admin.register(VolForecastResult)
class VolForecastResultAdmin(ReadOnly):
    list_display = ("forecast", "status", "actual_ratio", "inside_interval")


@admin.register(OhlcForecast)
class OhlcForecastAdmin(ReadOnly):
    list_display = ("base_time", "model_version", "mode", "timeframe", "horizon")
    list_filter = ("mode", "timeframe")


@admin.register(OhlcHorizonResult)
class OhlcHorizonResultAdmin(ReadOnly):
    list_display = ("forecast", "h", "status")
    list_filter = ("status",)
admin.site.register(DatasetVersion)
admin.site.register(ExperimentRun)