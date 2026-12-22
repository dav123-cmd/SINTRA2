def detect_patterns(df, lookback=3):
    """Candlestick shapes on the last few completed candles. Hammer and
    shooting star also need a prior 5-candle move in the matching direction."""
    o = df["open"].to_numpy()
    h = df["high"].to_numpy()
    l = df["low"].to_numpy()
    c = df["close"].to_numpy()
    times = df["open_time"].to_numpy()
    found = []

    for i in range(max(1, len(df) - lookback), len(df)):
        rng = h[i] - l[i]
        if rng <= 0:
            continue
        body = abs(c[i] - o[i])
        upper = h[i] - max(o[i], c[i])
        lower = min(o[i], c[i]) - l[i]
        ago = len(df) - 1 - i
        t = int(times[i])

        def add(name, bias):
            found.append({"pattern": name, "bias": bias, "candles_ago": ago, "time": t})

        if body <= 0.1 * rng:
            add("doji", "neutral")
        elif body <= 0.35 * rng and i >= 6:
            if lower >= 2 * body and upper <= body and c[i - 1] < c[i - 6]:
                add("hammer", "bullish")
            elif upper >= 2 * body and lower <= body and c[i - 1] > c[i - 6]:
                add("shooting_star", "bearish")

        prev_body = abs(c[i - 1] - o[i - 1])
        if (c[i - 1] < o[i - 1] and c[i] > o[i] and o[i] <= c[i - 1]
                and c[i] >= o[i - 1] and body > prev_body):
            add("bullish_engulfing", "bullish")
        if (c[i - 1] > o[i - 1] and c[i] < o[i] and o[i] >= c[i - 1]
                and c[i] <= o[i - 1] and body > prev_body):
            add("bearish_engulfing", "bearish")
        if h[i] < h[i - 1] and l[i] > l[i - 1]:
            add("inside_bar", "neutral")
    return found