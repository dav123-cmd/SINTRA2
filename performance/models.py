from django.db import models

# Create your models here.
from django.db import models


class Immutable(models.Model):
    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise RuntimeError("Performance evidence is immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError("Performance evidence cannot be deleted.")


class CounterfactualResult(Immutable):
    """What a proposal that never traded would have done. Hypothetical, never realised."""
    decision = models.OneToOneField("central_ai.Decision", on_delete=models.PROTECT,
                                    related_name="counterfactual")
    category = models.CharField(max_length=20, db_index=True)
    side = models.CharField(max_length=4)
    symbol = models.CharField(max_length=20)
    timeframe = models.CharField(max_length=4)
    strategy = models.CharField(max_length=20, blank=True, default="")
    regime = models.CharField(max_length=20, blank=True, default="")
    status = models.CharField(max_length=10)  # resolved or void
    reason = models.CharField(max_length=200, blank=True, default="")
    entry = models.FloatField(null=True)
    entry_source = models.CharField(max_length=14, blank=True, default="")
    atr = models.FloatField(null=True)
    stop_mult = models.FloatField(null=True)
    rr = models.FloatField(null=True)
    stop = models.FloatField(null=True)
    target = models.FloatField(null=True)
    horizon = models.IntegerField()
    outcome = models.CharField(max_length=8, blank=True, default="")  # stop, target, timeout
    r = models.FloatField(null=True)
    candles_to_exit = models.IntegerField(null=True)
    ambiguous = models.BooleanField(default=False)
    evaluated_at = models.DateTimeField(auto_now_add=True)


class PerformanceSnapshot(models.Model):
    """A derived report. Recomputable from the permanent evidence, so old ones are pruned."""
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    inputs = models.JSONField()
    trades_closed = models.IntegerField()
    cf_resolved = models.IntegerField()
    forecasts_evaluated = models.IntegerField()
    report = models.JSONField()

    class Meta:
        ordering = ["-id"]


class RetrainRun(Immutable):
    incumbent = models.ForeignKey("ml_lab.ModelVersion", on_delete=models.PROTECT,
                                  related_name="retrain_as_incumbent")
    challenger = models.ForeignKey("ml_lab.ModelVersion", null=True, blank=True,
                                   on_delete=models.PROTECT, related_name="retrain_as_challenger")
    dataset = models.ForeignKey("ml_lab.DatasetVersion", null=True, blank=True,
                                on_delete=models.PROTECT, related_name="retrain_runs")
    trigger = models.CharField(max_length=200)
    status = models.CharField(max_length=10)  # completed or failed
    recommendation = models.CharField(max_length=24, blank=True, default="")
    detail = models.CharField(max_length=500, blank=True, default="")
    comparison = models.JSONField(default=dict)
    validation = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-id"]