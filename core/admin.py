from django.contrib import admin

# Register your models here.
from django.contrib import admin
from .models import SystemControl, ServiceStatus
from .models import BackupRecord


@admin.register(BackupRecord)
class BackupRecordAdmin(admin.ModelAdmin):
    list_display = ("created_at", "kind", "status", "size_bytes", "path")
    list_filter = ("kind", "status")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    
admin.site.register(SystemControl)
admin.site.register(ServiceStatus)