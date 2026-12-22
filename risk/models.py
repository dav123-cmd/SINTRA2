from django.db import models

# Create your models here.
from django.conf import settings as dj_settings
from django.db import models

from .limits import DEFAULTS as D


class Immutable(models.Model):
    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise RuntimeError("Risk records are immutable.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError("Risk records cannot be deleted.")


class RiskSettings(models.Model):
    risk_per_trade_pct = models.FloatField(default=D["risk_per_trade_pct"])
    max_total_risk_pct = models.FloatField(default=D["max_total_risk_pct"])
    max_open_positions = models.IntegerField(default=D["max_open_positions"])
    max_daily_loss_pct = models.FloatField(default=D["max_daily_loss_pct"])
    max_drawdown_pct = models.FloatField(default=D["max_drawdown_pct"])
    max_leverage = models.FloatField(default=D["max_leverage"])
    account_leverage = models.FloatField(default=D["account_leverage"])
    max_margin_usage_pct = models.FloatField(default=D["max_margin_usage_pct"])
    max_spread_pips = models.FloatField(default=D["max_spread_pips"])
    max_spread_atr_ratio = models.FloatField(default=D["max_spread_atr_ratio"])
    max_slippage_pips = models.FloatField(default=D["max_slippage_pips"])
    stop_atr_multiple = models.FloatField(default=D["stop_atr_multiple"])
    min_stop_atr = models.FloatField(default=D["min_stop_atr"])
    reward_risk = models.FloatField(default=D["reward_risk"])
    min_reward_risk = models.FloatField(default=D["min_reward_risk"])
    min_lot = models.FloatField(default=D["min_lot"])
    max_lot = models.FloatField(default=D["max_lot"])
    lot_step = models.FloatField(default=D["lot_step"])
    approval_ttl_seconds = models.IntegerField(default=D["approval_ttl_seconds"])
    max_tick_age_seconds = models.IntegerField(default=D["max_tick_age_seconds"])
    paper_starting_balance = models.FloatField(default=D["paper_starting_balance"])
    allow_hedging = models.BooleanField(default=D["allow_hedging"])
    block_on_unknown_event_risk = models.BooleanField(default=D["block_on_unknown_event_risk"])
    block_on_caution_event_risk = models.BooleanField(default=D["block_on_caution_event_risk"])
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


class RiskSettingsChange(Immutable):
    field = models.CharField(max_length=40)
    old_value = models.CharField(max_length=40)
    new_value = models.CharField(max_length=40)
    actor = models.ForeignKey(dj_settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    note = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]


class RiskVerdict(Immutable):
    verdict_id = models.CharField(max_length=32, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    symbol = models.CharField(max_length=20)
    side = models.CharField(max_length=4)
    timeframe = models.CharField(max_length=4)
    strategy = models.CharField(max_length=20, blank=True)
    origin = models.CharField(max_length=20)
    is_paper = models.BooleanField(default=True)
    decision_id = models.CharField(max_length=32, blank=True, db_index=True)
    approved = models.BooleanField(db_index=True)
    purpose = models.CharField(max_length=8, default="gate", db_index=True)  # gate or preview
    # Order terms exist only on approved verdicts. Rejected ones keep their
    # computed figures inside details["proposed"], never as order columns.
    volume = models.FloatField(null=True)
    entry_reference = models.FloatField(null=True)
    stop_loss = models.FloatField(null=True)
    take_profit = models.FloatField(null=True)
    risk_money = models.FloatField(null=True)
    risk_pct = models.FloatField(null=True)
    notional = models.FloatField(null=True)
    max_slippage_pips = models.FloatField(null=True)
    expires_at = models.DateTimeField(null=True)
    reasons = models.JSONField()
    checks = models.JSONField()
    adjustments = models.JSONField()
    details = models.JSONField()

    class Meta:
        ordering = ["-created_at"]


class ApprovalUse(Immutable):
    verdict = models.OneToOneField(RiskVerdict, on_delete=models.PROTECT, related_name="use")
    reference = models.CharField(max_length=100, blank=True)
    used_at = models.DateTimeField(auto_now_add=True)