CF_HORIZON = 24   # candles of the decision's own timeframe; a convention
MAX_EXTRA = 2     # same gap tolerance as training and forecasting


def simulate(side, entry, atr, candles, stop_mult, rr, horizon):
    """Walk forward candle by candle. A candle that touches both levels counts as a
    stop, the conservative choice. Caller guarantees len(candles) >= horizon."""
    direction = 1 if side == "buy" else -1
    dist = atr * stop_mult
    stop = entry - direction * dist
    target = entry + direction * dist * rr
    seen = candles[:horizon]
    for i, c in enumerate(seen, start=1):
        if direction == 1:
            hit_stop, hit_target = c["low"] <= stop, c["high"] >= target
        else:
            hit_stop, hit_target = c["high"] >= stop, c["low"] <= target
        if hit_stop:
            return {"outcome": "stop", "r": -1.0, "candles": i, "ambiguous": bool(hit_target),
                    "stop": stop, "target": target}
        if hit_target:
            return {"outcome": "target", "r": float(rr), "candles": i, "ambiguous": False,
                    "stop": stop, "target": target}
    last = seen[-1]
    return {"outcome": "timeout", "r": (last["close"] - entry) * direction / dist,
            "candles": len(seen), "ambiguous": False, "stop": stop, "target": target}


def has_gap(base_time, candles, step, max_extra=MAX_EXTRA):
    prev = base_time
    for c in candles:
        if c["open_time"] - prev > (1 + max_extra) * step:
            return True
        prev = c["open_time"]
    return False