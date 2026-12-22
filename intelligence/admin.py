from django.contrib import admin

# Register your models here.
from django.contrib import admin
from .models import CalendarSync, EconomicEvent, ScanRecord


@admin.register(EconomicEvent)
class EconomicEventAdmin(admin.ModelAdmin):
    list_display = ("scheduled_at", "currency", "impact", "category", "title", "provider")
    list_filter = ("impact", "currency", "category", "provider")
    search_fields = ("title",)

@admin.register(ScanRecord)
class ScanRecordAdmin(admin.ModelAdmin):
    list_display = ("created_at", "timeframe", "status", "direction", "score", "quality")
    list_filter = ("status", "timeframe", "quality")

@admin.register(CalendarSync)
class CalendarSyncAdmin(admin.ModelAdmin):
    list_display = ("created_at", "provider", "status", "fetched", "parsed", "detail")
    list_filter = ("provider", "status")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False