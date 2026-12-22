from django.db import models

# Create your models here.
from django.db import models
from django.db.models import Q


class EconomicEvent(models.Model):
    class Impact(models.TextChoices):
        LOW = "low", "Low"
        MEDIUM = "medium", "Medium"
        HIGH = "high", "High"

    class Category(models.TextChoices):
        ECONOMIC = "economic", "Economic release"
        CENTRAL_BANK = "central_bank", "Central bank"
        GEOPOLITICAL = "geopolitical", "Geopolitical"

    provider = models.CharField(max_length=30, default="manual")
    external_id = models.CharField(max_length=100, blank=True)
    title = models.CharField(max_length=200)
    currency = models.CharField(max_length=3, help_text="Three-letter code, or ALL")
    category = models.CharField(max_length=15, choices=Category.choices,
                                default=Category.ECONOMIC)
    impact = models.CharField(max_length=6, choices=Impact.choices)
    scheduled_at = models.DateTimeField(db_index=True)  # stored in UTC
    forecast = models.CharField(max_length=50, blank=True)
    previous = models.CharField(max_length=50, blank=True)
    actual = models.CharField(max_length=50, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["scheduled_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "external_id"],
                condition=~Q(external_id=""),
                name="uniq_event_per_provider",
            )
        ]

    def __str__(self):
        return f"{self.scheduled_at:%Y-%m-%d %H:%M} {self.currency} {self.title}"

class ScanRecord(models.Model):
    symbol = models.CharField(max_length=20)
    timeframe = models.CharField(max_length=4)
    status = models.CharField(max_length=12)
    direction = models.CharField(max_length=7, blank=True)
    score = models.FloatField(null=True)
    quality = models.CharField(max_length=8, blank=True)
    payload = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["symbol", "timeframe", "-created_at"])]


class CalendarSync(models.Model):
    provider = models.CharField(max_length=30)
    status = models.CharField(max_length=10, db_index=True)  # success or failed
    window_start = models.DateTimeField(null=True)
    window_end = models.DateTimeField(null=True)
    fetched = models.IntegerField(default=0)
    parsed = models.IntegerField(default=0)
    created_count = models.IntegerField(default=0)
    updated_count = models.IntegerField(default=0)
    removed_count = models.IntegerField(default=0)
    skipped = models.JSONField(default=dict)
    max_event_time = models.DateTimeField(null=True)
    detail = models.CharField(max_length=300, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-id"]