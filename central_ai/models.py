from django.db import models

# Create your models here.
from django.db import models
from django.utils import timezone


class AIState(models.Model):
    """Single row holding the brain's actual current state."""
    state = models.CharField(max_length=30, default="INITIALIZING")
    detail = models.CharField(max_length=300, blank=True)
    since = models.DateTimeField(default=timezone.now)

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class StateTransition(models.Model):
    from_state = models.CharField(max_length=30)
    to_state = models.CharField(max_length=30)
    reason = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]


class Immutable(models.Model):
    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise RuntimeError("Decision records are immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError("Decision records cannot be deleted.")


class Decision(Immutable):
    decision_id = models.CharField(max_length=32, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    symbol = models.CharField(max_length=20)
    timeframe = models.CharField(max_length=4)
    base_time = models.BigIntegerField()  # open time of the latest candle on that timeframe
    bid = models.FloatField(null=True)
    ask = models.FloatField(null=True)
    spread = models.FloatField(null=True)
    regime = models.CharField(max_length=20, blank=True)
    strategy = models.CharField(max_length=20, blank=True)
    action = models.CharField(max_length=8)  # BUY, SELL, HOLD, NO_TRADE
    direction = models.CharField(max_length=7, blank=True)
    score = models.FloatField(null=True)
    quality = models.CharField(max_length=8, blank=True)
    explanation = models.TextField()
    reasons = models.JSONField()
    evidence = models.JSONField()
    edge_validated = models.BooleanField(default=False)
    recommendation_only = models.BooleanField(default=True)
    # State at creation. Later risk, approval, execution and outcome events
    # are recorded in separate tables in Phase 5, never by editing this row.
    risk_status = models.CharField(max_length=20, default="not_assessed")
    approval_status = models.CharField(max_length=20, default="not_requested")
    execution_status = models.CharField(max_length=20, default="not_executed")
    outcome = models.CharField(max_length=20, default="none")

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(
            fields=["symbol", "timeframe", "base_time", "action"],
            name="uniq_decision_per_candle_action")]


class EngineEvent(models.Model):
    """One real engine invocation by the brain cycle. Telemetry, pruned after 7 days."""
    engine = models.CharField(max_length=30, db_index=True)
    detail = models.CharField(max_length=300, blank=True)
    duration_ms = models.IntegerField(null=True)
    ok = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-id"]