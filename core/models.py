from django.db import models

# Create your models here.
from django.conf import settings
from django.db import models


class SystemControl(models.Model):
    """Singleton row holding the global safety switches."""
    emergency_stop = models.BooleanField(default=False)
    live_trading_authorised = models.BooleanField(default=False)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    changed_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class ServiceStatus(models.Model):
    class State(models.TextChoices):
        OPERATIONAL = "operational", "Operational"
        DEGRADED = "degraded", "Degraded"
        DISCONNECTED = "disconnected", "Disconnected"
        PENDING = "pending", "Pending implementation"

    name = models.CharField(max_length=100, unique=True)
    state = models.CharField(max_length=15, choices=State.choices, default=State.PENDING)
    detail = models.CharField(max_length=300, blank=True)
    last_heartbeat = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.name}: {self.state}"

class BackupRecord(models.Model):
    kind = models.CharField(max_length=8)  # db or files
    path = models.CharField(max_length=400, blank=True, default="")
    db_name = models.CharField(max_length=63, blank=True, default="")
    status = models.CharField(max_length=10, db_index=True)  # running, created, verified, failed, pruned
    size_bytes = models.BigIntegerField(null=True, blank=True)
    sha256 = models.CharField(max_length=64, blank=True, default="")
    detail = models.CharField(max_length=500, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-id"]