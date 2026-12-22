from django.db import models

# Create your models here.
from django.conf import settings as dj_settings
from django.db import models


class Immutable(models.Model):
    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise RuntimeError("Execution records are immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError("Execution records cannot be deleted.")


class ExecutionSettings(models.Model):
    MODES = [("off", "Off"), ("approval", "Owner approval"),
             ("auto_paper", "Automatic (paper only)")]
    POLICIES = [("hold", "Hold positions"), ("close_all", "Close all paper positions")]

    mode = models.CharField(max_length=12, choices=MODES, default="off")
    emergency_policy = models.CharField(max_length=10, choices=POLICIES, default="hold")
    approval_window_minutes = models.IntegerField(default=10)
    max_auto_orders_per_hour = models.IntegerField(default=2)
    updated_by = models.ForeignKey(dj_settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class ExecutionSettingsChange(Immutable):
    field = models.CharField(max_length=40)
    old_value = models.CharField(max_length=40)
    new_value = models.CharField(max_length=40)
    actor = models.ForeignKey(dj_settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    note = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]


class TradeRequest(models.Model):
    """One proposal's journey after the brain recommended it. The decision row
    itself is immutable, so its lifecycle lives here and in ExecutionEvent."""
    decision_id = models.CharField(max_length=32, unique=True)
    symbol = models.CharField(max_length=20)
    side = models.CharField(max_length=4)
    timeframe = models.CharField(max_length=4)
    strategy = models.CharField(max_length=20, blank=True, default="")
    mode = models.CharField(max_length=12)
    status = models.CharField(max_length=20, db_index=True)
    explanation = models.TextField(blank=True, default="")
    preview = models.JSONField(null=True, blank=True)
    preview_verdict_id = models.CharField(max_length=32, blank=True, default="")
    verdict_id = models.CharField(max_length=32, blank=True, default="")
    position = models.OneToOneField("brokers.Position", null=True, blank=True,
                                    on_delete=models.PROTECT, related_name="trade_request")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(dj_settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL)
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=300, blank=True, default="")
    detail = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        ordering = ["-created_at"]


class ExecutionEvent(Immutable):
    request = models.ForeignKey(TradeRequest, null=True, blank=True, on_delete=models.PROTECT,
                                related_name="events")
    decision_id = models.CharField(max_length=32, blank=True, default="", db_index=True)
    kind = models.CharField(max_length=30)
    detail = models.CharField(max_length=300, blank=True, default="")
    data = models.JSONField(default=dict)
    position_id = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-id"]