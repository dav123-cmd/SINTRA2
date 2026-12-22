
from django.conf import settings
from django.db import models
from django.db.models import Q

class DatasetVersion(models.Model):
    name = models.CharField(max_length=150, unique=True)
    symbol = models.CharField(max_length=20)
    timeframe = models.CharField(max_length=4)
    horizon = models.IntegerField()
    k = models.FloatField()
    rows = models.IntegerField()
    first_time = models.BigIntegerField()
    last_time = models.BigIntegerField()
    class_counts = models.JSONField()
    validation = models.JSONField()
    build_report = models.JSONField()
    fold_count = models.IntegerField()
    content_hash = models.CharField(max_length=64)
    file_path = models.CharField(max_length=300)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name


class ExperimentRun(models.Model):
    dataset = models.ForeignKey(DatasetVersion, on_delete=models.PROTECT, related_name="runs")
    config = models.JSONField()
    results = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

class ModelVersion(models.Model):
    class Stage(models.TextChoices):
        EXPERIMENTAL = "experimental", "Experimental"
        VALIDATED = "validated", "Validated"
        APPROVED = "approved", "Approved"
        PRODUCTION = "production", "Production"
        RETIRED = "retired", "Retired"

    name = models.CharField(max_length=120)
    version = models.IntegerField()
    algorithm = models.CharField(max_length=40)
    objective = models.CharField(max_length=120)
    stage = models.CharField(max_length=12, choices=Stage.choices,
                             default=Stage.EXPERIMENTAL)
    dataset = models.ForeignKey(DatasetVersion, on_delete=models.PROTECT,
                                related_name="model_versions")
    run = models.ForeignKey(ExperimentRun, on_delete=models.PROTECT,
                            related_name="model_versions", null=True)
    features = models.JSONField()
    params = models.JSONField()
    fit_rows = models.IntegerField()
    fit_first_time = models.BigIntegerField()
    fit_last_time = models.BigIntegerField()
    metrics = models.JSONField()
    artifact_path = models.CharField(max_length=300)
    artifact_hash = models.CharField(max_length=64)
    code_version = models.CharField(max_length=80)
    library_versions = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "-version"]
        constraints = [
            models.UniqueConstraint(fields=["name", "version"], name="uniq_model_version"),
            models.UniqueConstraint(fields=["name"], condition=Q(stage="production"),
                                    name="one_production_per_name"),
        ]

    def __str__(self):
        return f"{self.name} v{self.version} ({self.stage})"


class StageTransition(models.Model):
    version = models.ForeignKey(ModelVersion, on_delete=models.PROTECT,
                                related_name="transitions")
    from_stage = models.CharField(max_length=12, blank=True)
    to_stage = models.CharField(max_length=12)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True,
                              on_delete=models.SET_NULL)
    note = models.CharField(max_length=500)
    evidence = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class Immutable(models.Model):
    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise RuntimeError("Forecast records are immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError("Forecast records cannot be deleted.")


class Forecast(Immutable):
    model_version = models.ForeignKey(ModelVersion, on_delete=models.PROTECT,
                                      related_name="forecasts")
    mode = models.CharField(max_length=10)  # production or research
    stage_at_forecast = models.CharField(max_length=12)
    symbol = models.CharField(max_length=20)
    timeframe = models.CharField(max_length=4)
    horizon = models.IntegerField()
    k = models.FloatField()
    base_time = models.BigIntegerField()  # open time of the last completed candle
    base_close = models.FloatField()
    atr_base = models.FloatField()
    adx_base = models.FloatField(null=True)
    spread = models.FloatField(null=True)
    prob_down = models.FloatField()
    prob_flat = models.FloatField()
    prob_up = models.FloatField()
    predicted = models.SmallIntegerField()
    confidence = models.FloatField()
    baseline_momentum = models.SmallIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-base_time"]
        constraints = [models.UniqueConstraint(
            fields=["model_version", "base_time"], name="uniq_forecast_per_candle")]
        indexes = [models.Index(fields=["symbol", "timeframe", "-base_time"])]


class ForecastResult(Immutable):
    forecast = models.OneToOneField(Forecast, on_delete=models.PROTECT,
                                    related_name="result")
    status = models.CharField(max_length=10)  # evaluated or void
    reason = models.CharField(max_length=200, blank=True)
    target_time = models.BigIntegerField(null=True)
    target_close = models.FloatField(null=True)
    fwd_ret = models.FloatField(null=True)
    actual = models.SmallIntegerField(null=True)
    correct = models.BooleanField(null=True)
    baseline_correct = models.BooleanField(null=True)
    net_ret = models.FloatField(null=True)
    evaluated_at = models.DateTimeField(auto_now_add=True)


class VolForecast(Immutable):
    model_version = models.ForeignKey(ModelVersion, on_delete=models.PROTECT,
                                      related_name="volforecasts")
    mode = models.CharField(max_length=10)
    stage_at_forecast = models.CharField(max_length=12)
    symbol = models.CharField(max_length=20)
    timeframe = models.CharField(max_length=4)
    horizon = models.IntegerField()
    base_time = models.BigIntegerField()
    base_close = models.FloatField()
    atr_base = models.FloatField()
    adx_base = models.FloatField(null=True)
    q10 = models.FloatField()   # forecast range in ATR units
    q50 = models.FloatField()
    q90 = models.FloatField()
    b10 = models.FloatField()   # hour-of-day baseline, same units
    b50 = models.FloatField()
    b90 = models.FloatField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-base_time"]
        constraints = [models.UniqueConstraint(
            fields=["model_version", "base_time"], name="uniq_volforecast_per_candle")]


class VolForecastResult(Immutable):
    forecast = models.OneToOneField(VolForecast, on_delete=models.PROTECT,
                                    related_name="result")
    status = models.CharField(max_length=10)
    reason = models.CharField(max_length=200, blank=True)
    actual_ratio = models.FloatField(null=True)
    actual_range_price = models.FloatField(null=True)
    inside_interval = models.BooleanField(null=True)
    pinball_model = models.FloatField(null=True)
    pinball_baseline = models.FloatField(null=True)
    abs_err_model = models.FloatField(null=True)
    abs_err_baseline = models.FloatField(null=True)
    evaluated_at = models.DateTimeField(auto_now_add=True)

class OhlcForecast(Immutable):
    model_version = models.ForeignKey(ModelVersion, on_delete=models.PROTECT,
                                      related_name="ohlcforecasts")
    mode = models.CharField(max_length=10)
    stage_at_forecast = models.CharField(max_length=12)
    symbol = models.CharField(max_length=20)
    timeframe = models.CharField(max_length=4)
    horizon = models.IntegerField()
    base_time = models.BigIntegerField()
    base_close = models.FloatField()
    atr_base = models.FloatField()
    adx_base = models.FloatField(null=True)
    horizons = models.JSONField()   # per-horizon quantiles in ATR units, never edited
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-base_time"]
        constraints = [models.UniqueConstraint(
            fields=["model_version", "base_time"], name="uniq_ohlcforecast_per_candle")]
        indexes = [models.Index(fields=["symbol", "timeframe", "-base_time"])]


class OhlcHorizonResult(Immutable):
    forecast = models.ForeignKey(OhlcForecast, on_delete=models.PROTECT, related_name="results")
    h = models.SmallIntegerField()
    status = models.CharField(max_length=10)   # evaluated or void
    reason = models.CharField(max_length=200, blank=True, default="")
    target_time = models.BigIntegerField(null=True)
    detail = models.JSONField(default=dict)
    evaluated_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["forecast", "h"], name="uniq_ohlc_result")]