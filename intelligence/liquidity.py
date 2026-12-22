import numpy as np
import pandas as pd


def equal_levels(swings, tol, df):
    """Clusters of confirmed swing highs (or lows) within tol of each other."""
    out = []
    for kind in ("high", "low"):
        pts = sorted((s for s in swings if s["type"] == kind), key=lambda s: s["price"])
        groups, cur = [], []
        for p in pts:
            if cur and abs(p["price"] - sum(x["price"] for x in cur) / len(cur)) > tol:
                groups.append(cur)
                cur = []
            cur.append(p)
        if cur:
            groups.append(cur)
        for g in groups:
            if len(g) < 2:
                continue
            price = max(x["price"] for x in g) if kind == "high" else min(x["price"] for x in g)
            last_i = max(x["i"] for x in g)
            after = df.iloc[last_i + 1:]
            swept = bool((after["high"] > price).any()) if kind == "high" \
                else bool((after["low"] < price).any())
            out.append({
                "type": "equal_highs" if kind == "high" else "equal_lows",
                "price": round(price, 6), "touches": len(g),
                "first_time": min(x["time"] for x in g),
                "last_time": max(x["time"] for x in g),
                "swept": swept, "basis": "calculated",
            })
    out.sort(key=lambda x: x["last_time"])
    return out[-8:]


def detect_sweeps(df, swings, n=3, lookback=10):
    """A candle whose wick passes an untouched confirmed swing level and which
    closes back on the original side. Only swings confirmed before the candle
    are used."""
    h = df["high"].to_numpy()
    l = df["low"].to_numpy()
    c = df["close"].to_numpy()
    times = df["open_time"].to_numpy()
    found = []
    for j in range(max(1, len(df) - lookback), len(df)):
        prior = [s for s in swings if s["i"] + n < j]
        best = {}
        for s in prior:
            seg_hi = h[s["i"] + 1:j]
            seg_lo = l[s["i"] + 1:j]
            if s["type"] == "high":
                untouched = len(seg_hi) == 0 or seg_hi.max() <= s["price"]
                if untouched and h[j] > s["price"] and c[j] < s["price"]:
                    pen = h[j] - s["price"]
                    if "buy_side" not in best or pen > best["buy_side"][0]:
                        best["buy_side"] = (pen, s)
            else:
                untouched = len(seg_lo) == 0 or seg_lo.min() >= s["price"]
                if untouched and l[j] < s["price"] and c[j] > s["price"]:
                    pen = s["price"] - l[j]
                    if "sell_side" not in best or pen > best["sell_side"][0]:
                        best["sell_side"] = (pen, s)
        for side, (pen, s) in best.items():
            above = side == "buy_side"
            found.append({
                "side": side, "level": round(s["price"], 6),
                "time": int(times[j]), "candles_ago": len(df) - 1 - j,
                "basis": "calculated",
                "observed": (f"Wick went {pen:.5f} {'above' if above else 'below'} the "
                             f"swing {'high' if above else 'low'} and the candle closed back "
                             f"{'below' if above else 'above'} it."),
                "hypothesis": ("Possible run of resting orders "
                               f"{'above' if above else 'below'} the level. Inferred only; "
                               "no order data confirms it."),
            })
    return found


def fair_value_gaps(df, min_size, max_age=100):
    """Three-candle gaps between candle i-2 and candle i. Fully filled gaps
    are dropped; partially filled ones are kept and labelled."""
    h = df["high"].to_numpy()
    l = df["low"].to_numpy()
    times = df["open_time"].to_numpy()
    out = []
    for i in range(max(2, len(df) - max_age), len(df)):
        if l[i] > h[i - 2]:
            kind, low, high = "bullish", h[i - 2], l[i]
        elif h[i] < l[i - 2]:
            kind, low, high = "bearish", h[i], l[i - 2]
        else:
            continue
        if high - low < min_size:
            continue
        status = "open"
        if i + 1 < len(df):
            if kind == "bullish":
                deepest = l[i + 1:].min()
                status = "filled" if deepest <= low else \
                    "partially_filled" if deepest < high else "open"
            else:
                deepest = h[i + 1:].max()
                status = "filled" if deepest >= high else \
                    "partially_filled" if deepest > low else "open"
        if status == "filled":
            continue
        out.append({
            "kind": kind, "low": round(float(low), 6), "high": round(float(high), 6),
            "status": status, "time": int(times[i]),
            "candles_ago": len(df) - 1 - i, "basis": "calculated",
        })
    return out[-6:]


def displacements(df, atr_series, mult=1.5):
    """Imbalance proxy: a single candle whose body is at least mult times ATR."""
    o = df["open"].to_numpy()
    c = df["close"].to_numpy()
    t = df["open_time"].to_numpy()
    a = atr_series.to_numpy()
    out = []
    for i in range(len(df)):
        if np.isnan(a[i]) or a[i] <= 0:
            continue
        body = c[i] - o[i]
        if abs(body) >= mult * a[i]:
            out.append({
                "i": i, "time": int(t[i]),
                "direction": "up" if body > 0 else "down",
                "body_atr": round(float(abs(body) / a[i]), 2),
                "basis": "calculated",
            })
    return out


def order_blocks(df, disp, max_back=5, limit=4):
    """The last opposite-coloured candle before a displacement candle, kept
    only while price has not returned into its range."""
    o = df["open"].to_numpy()
    c = df["close"].to_numpy()
    h = df["high"].to_numpy()
    l = df["low"].to_numpy()
    out = []
    for d in disp:
        i = d["i"]
        for k in range(i - 1, max(i - max_back, 0) - 1, -1):
            wants_bearish = d["direction"] == "up"
            if (wants_bearish and c[k] < o[k]) or (not wants_bearish and c[k] > o[k]):
                low, high = float(l[k]), float(h[k])
                later_l, later_h = l[i + 1:], h[i:]
                mitigated = (len(later_l) > 0 and later_l.min() <= high) if wants_bearish \
                    else (len(later_h) > 0 and later_h.max() >= low)
                if not mitigated:
                    out.append({
                        "kind": "bullish" if wants_bearish else "bearish",
                        "low": round(low, 6), "high": round(high, 6),
                        "time": int(df["open_time"].iloc[k]),
                        "candles_ago": len(df) - 1 - k, "basis": "calculated",
                        "hypothesis": "Candle before a strong move; price may react on a "
                                      "return to it. Unvalidated idea, not a fact.",
                    })
                break
    return out[-limit:]


def analyse_liquidity(df, swings, atr_series, n=3):
    atr_v = atr_series.iloc[-1]
    if pd.isna(atr_v):
        return {"error": "ATR unavailable."}
    last_i = len(df) - 1
    disp = displacements(df, atr_series)
    recent = [dict((k, v) for k, v in d.items() if k != "i") | {"candles_ago": last_i - d["i"]}
              for d in disp if last_i - d["i"] <= 50][-5:]
    return {
        "equal_levels": equal_levels(swings, 0.1 * float(atr_v), df),
        "sweeps": detect_sweeps(df, swings, n),
        "fair_value_gaps": fair_value_gaps(df, 0.1 * float(atr_v)),
        "displacements": recent,
        "order_blocks": order_blocks(df, disp),
        "note": "'calculated' items are measured from candles. Hypotheses about "
                "stop runs or institutional activity are inferred and unconfirmed.",
    }