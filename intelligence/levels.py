FIB_RATIOS = (0.236, 0.382, 0.5, 0.618, 0.786)


def swing_points(df, n=3):
    """Fractal swings: a bar higher (or lower) than the n bars on each side.
    The last n bars can never be swings, because they are not yet confirmed."""
    high = df["high"].to_numpy()
    low = df["low"].to_numpy()
    times = df["open_time"].to_numpy()
    out = []
    for i in range(n, len(df) - n):
        is_high = high[i] > high[i - n:i].max() and high[i] > high[i + 1:i + n + 1].max()
        is_low = low[i] < low[i - n:i].min() and low[i] < low[i + 1:i + n + 1].min()
        if is_high == is_low:  # neither, or an ambiguous outside bar
            continue
        out.append({
            "i": i,
            "time": int(times[i]),
            "price": float(high[i] if is_high else low[i]),
            "type": "high" if is_high else "low",
        })
    return out


def sr_zones(swings, tolerance, last_close, min_touches=2, max_zones=8):
    """Cluster nearby swing prices into zones. A zone is a calculated
    observation of repeated turning points, not a prediction."""
    clusters = []
    for p in sorted(swings, key=lambda s: s["price"]):
        if clusters:
            mean = sum(x["price"] for x in clusters[-1]) / len(clusters[-1])
            if abs(p["price"] - mean) <= tolerance:
                clusters[-1].append(p)
                continue
        clusters.append([p])
    zones = []
    for c in clusters:
        if len(c) < min_touches:
            continue
        prices = [x["price"] for x in c]
        price = sum(prices) / len(prices)
        zones.append({
            "price": round(price, 6),
            "low": round(min(prices), 6),
            "high": round(max(prices), 6),
            "touches": len(c),
            "kind": "support" if price < last_close else "resistance",
            "last_touch_time": max(x["time"] for x in c),
        })
    zones.sort(key=lambda z: z["touches"], reverse=True)
    return zones[:max_zones]


def fibonacci(swings):
    """Retracement levels for the most recent swing leg."""
    highs = [s for s in swings if s["type"] == "high"]
    lows = [s for s in swings if s["type"] == "low"]
    if not highs or not lows:
        return None
    hi, lo = highs[-1], lows[-1]
    rng = hi["price"] - lo["price"]
    if rng <= 0:
        return None
    if hi["i"] > lo["i"]:
        direction = "up"  # up leg; retracements measured down from the high
        levels = {str(r): round(hi["price"] - r * rng, 6) for r in FIB_RATIOS}
    else:
        direction = "down"  # down leg; retracements measured up from the low
        levels = {str(r): round(lo["price"] + r * rng, 6) for r in FIB_RATIOS}
    return {"direction": direction, "swing_high": hi["price"],
            "swing_low": lo["price"], "levels": levels}


def breakout(df, lookback=20):
    """Did the last completed candle close beyond the previous N-candle range?"""
    result = {"direction": None, "lookback": lookback, "level": None}
    if len(df) < lookback + 2:
        return result
    prior = df.iloc[-lookback - 1:-1]
    last_close = float(df["close"].iloc[-1])
    top, bottom = float(prior["high"].max()), float(prior["low"].min())
    if last_close > top:
        result.update(direction="up", level=top)
    elif last_close < bottom:
        result.update(direction="down", level=bottom)
    return result