from django.db import models

# Create your models here.
from django.db import models


class Tick(models.Model):
    symbol = models.CharField(max_length=20)
    epoch = models.BigIntegerField()
    bid = models.DecimalField(max_digits=12, decimal_places=5)
    ask = models.DecimalField(max_digits=12, decimal_places=5)
    quote = models.DecimalField(max_digits=12, decimal_places=5)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["symbol", "epoch"], name="uniq_tick")
        ]
        indexes = [models.Index(fields=["symbol", "-epoch"])]

    @property
    def spread(self):
        return self.ask - self.bid


class Candle(models.Model):
    symbol = models.CharField(max_length=20)
    timeframe = models.CharField(max_length=4)  # M1, M5, M15, M30, H1, H4, D1, W1
    open_time = models.BigIntegerField()  # epoch seconds, UTC
    open = models.DecimalField(max_digits=12, decimal_places=5)
    high = models.DecimalField(max_digits=12, decimal_places=5)
    low = models.DecimalField(max_digits=12, decimal_places=5)
    close = models.DecimalField(max_digits=12, decimal_places=5)
    source = models.CharField(max_length=20, default="deriv")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["symbol", "timeframe", "open_time"], name="uniq_candle"
            )
        ]
        indexes = [models.Index(fields=["symbol", "timeframe", "-open_time"])]


class ConnectionEvent(models.Model):
    class Kind(models.TextChoices):
        CONNECTED = "connected", "Connected"
        DISCONNECTED = "disconnected", "Disconnected"
        ERROR = "error", "Error"

    provider = models.CharField(max_length=30, default="deriv")
    kind = models.CharField(max_length=15, choices=Kind.choices)
    detail = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]