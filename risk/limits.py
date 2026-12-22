DEFAULTS = {
    "risk_per_trade_pct": 0.5,
    "max_total_risk_pct": 2.0,
    "max_open_positions": 3,
    "max_daily_loss_pct": 2.0,
    "max_drawdown_pct": 10.0,
    "max_leverage": 10.0,
    "account_leverage": 30.0,
    "max_margin_usage_pct": 50.0,
    "max_spread_pips": 2.0,
    "max_spread_atr_ratio": 0.25,
    "max_slippage_pips": 1.0,
    "stop_atr_multiple": 1.5,
    "min_stop_atr": 0.5,
    "reward_risk": 2.0,
    "min_reward_risk": 1.5,
    "min_lot": 0.01,
    "max_lot": 1.0,
    "lot_step": 0.01,
    "approval_ttl_seconds": 60,
    "max_tick_age_seconds": 30,
    "paper_starting_balance": 10000.0,
    "allow_hedging": False,
    "block_on_unknown_event_risk": True,
    "block_on_caution_event_risk": False,
}

# Ceilings the owner cannot exceed through settings. Changing them needs a code change.
HARD_LIMITS = {
    "risk_per_trade_pct": (0.05, 2.0),
    "max_total_risk_pct": (0.1, 5.0),
    "max_open_positions": (1, 10),
    "max_daily_loss_pct": (0.1, 5.0),
    "max_drawdown_pct": (1.0, 25.0),
    "max_leverage": (1.0, 30.0),
    "account_leverage": (1.0, 100.0),
    "max_margin_usage_pct": (5.0, 80.0),
    "max_spread_pips": (0.1, 5.0),
    "max_spread_atr_ratio": (0.02, 0.5),
    "max_slippage_pips": (0.1, 3.0),
    "stop_atr_multiple": (0.5, 5.0),
    "min_stop_atr": (0.2, 3.0),
    "reward_risk": (1.0, 10.0),
    "min_reward_risk": (1.0, 5.0),
    "min_lot": (0.01, 1.0),
    "max_lot": (0.01, 5.0),
    "lot_step": (0.01, 1.0),
    "approval_ttl_seconds": (10, 300),
    "max_tick_age_seconds": (5, 60),
    "paper_starting_balance": (100.0, 1000000.0),
}

INT_FIELDS = {"max_open_positions", "approval_ttl_seconds", "max_tick_age_seconds"}
BOOL_FIELDS = {"allow_hedging", "block_on_unknown_event_risk", "block_on_caution_event_risk"}

RELATIONS = [
    ("risk_per_trade_pct", "max_total_risk_pct", "Risk per trade cannot exceed the total open risk limit."),
    ("min_lot", "max_lot", "Minimum lot cannot exceed the maximum lot."),
    ("min_stop_atr", "stop_atr_multiple", "Minimum stop cannot exceed the default stop multiple."),
    ("min_reward_risk", "reward_risk", "Minimum reward:risk cannot exceed the default reward:risk."),
]


def validate(values):
    errors = []
    for key, (lo, hi) in HARD_LIMITS.items():
        if not lo <= values[key] <= hi:
            errors.append(f"{key} must be between {lo} and {hi}.")
    for a, b, msg in RELATIONS:
        if values[a] > values[b]:
            errors.append(msg)
    return errors