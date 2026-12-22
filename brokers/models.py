from django.db import models

# Create your models here.
from django.conf import settings
from django.db import models


class Origin(models.TextChoices):
    AUTOMATED = "sintra_automated", "SINTRA automated"
    OWNER_APPROVED = "owner_approved", "Owner-approved SINTRA"
    EXTERNAL = "external", "Externally opened"
    MANUAL = "manual", "Owner manual"


class Order(models.Model):
    class Side(models.TextChoices):
        BUY = "buy", "Buy"
        SELL = "sell", "Sell"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        FILLED = "filled", "Filled"
        REJECTED = "rejected", "Rejected"
        CANCELLED = "cancelled", "Cancelled"

    broker = models.CharField(max_length=30)
    is_paper = models.BooleanField(default=True)
    symbol = models.CharField(max_length=20)
    side = models.CharField(max_length=4, choices=Side.choices)
    volume = models.DecimalField(max_digits=8, decimal_places=2)  # lots
    stop_loss = models.DecimalField(max_digits=12, decimal_places=5, null=True, blank=True)
    take_profit = models.DecimalField(max_digits=12, decimal_places=5, null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    origin = models.CharField(max_length=20, choices=Origin.choices)
    fill_price = models.DecimalField(max_digits=12, decimal_places=5, null=True, blank=True)
    broker_order_id = models.CharField(max_length=100, blank=True)  # set only by broker confirmation
    reject_reason = models.CharField(max_length=300, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    filled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


class Position(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Open"
        CLOSED = "closed", "Closed"

    order = models.OneToOneField(Order, on_delete=models.PROTECT, related_name="position")
    is_paper = models.BooleanField(default=True)
    symbol = models.CharField(max_length=20)
    side = models.CharField(max_length=4)
    volume = models.DecimalField(max_digits=8, decimal_places=2)
    open_price = models.DecimalField(max_digits=12, decimal_places=5)
    stop_loss = models.DecimalField(max_digits=12, decimal_places=5, null=True, blank=True)
    take_profit = models.DecimalField(max_digits=12, decimal_places=5, null=True, blank=True)
    status = models.CharField(max_length=6, choices=Status.choices, default=Status.OPEN)
    origin = models.CharField(max_length=20, choices=Origin.choices)
    opened_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    close_price = models.DecimalField(max_digits=12, decimal_places=5, null=True, blank=True)
    realized_pnl = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)