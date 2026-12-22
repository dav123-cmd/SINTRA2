from .levels import swing_points


def walk(df, n=3):
    """Walk candles in order. Returns labelled swings, structure events, bias.
    BOS: a close beyond the last swing in the direction of the current bias.
    CHoCH: a close beyond the last swing against the current bias."""
    swings = swing_points(df, n)
    closes = df["close"].to_numpy()
    times = df["open_time"].to_numpy()
    by_confirm = {}
    for s in swings:
        by_confirm.setdefault(s["i"] + n, []).append(s)

    labelled, events = [], []
    trend = None
    last = {"high": None, "low": None}

    for t in range(len(df)):
        for s in by_confirm.get(t, []):
            prev = last[s["type"]]
            label = None
            if prev is not None:
                if s["type"] == "high":
                    label = ("HH" if s["price"] > prev["price"]
                             else "LH" if s["price"] < prev["price"] else "EH")
                else:
                    label = ("HL" if s["price"] > prev["price"]
                             else "LL" if s["price"] < prev["price"] else "EL")
            node = dict(s, label=label, broken=False, confirmed_at=int(times[t]))
            last[s["type"]] = node
            labelled.append(node)

        c = float(closes[t])
        hi, lo = last["high"], last["low"]
        if hi is not None and not hi["broken"] and c > hi["price"]:
            hi["broken"] = True
            events.append({
                "type": "choch" if trend == "down" else "bos",
                "direction": "up", "level": hi["price"],
                "level_time": hi["time"], "time": int(times[t]), "index": t,
            })
            trend = "up"
        elif lo is not None and not lo["broken"] and c < lo["price"]:
            lo["broken"] = True
            events.append({
                "type": "choch" if trend == "up" else "bos",
                "direction": "down", "level": lo["price"],
                "level_time": lo["time"], "time": int(times[t]), "index": t,
            })
            trend = "down"
    return labelled, events, trend


def consolidation(df, atr_value, adx_value, window=20, max_range_atr=4.0, max_adx=25.0):
    """Range is tight relative to ATR and trend strength is low. The thresholds
    are conventions, not validated values."""
    if not atr_value or adx_value is None or len(df) < window:
        return {"active": None, "reason": "insufficient inputs"}
    tail = df.tail(window)
    ratio = float(tail["high"].max() - tail["low"].min()) / atr_value
    return {
        "active": bool(ratio <= max_range_atr and adx_value < max_adx),
        "range_atr_ratio": round(ratio, 2),
        "window": window,
    }


def analyse_structure(df, atr_value=None, adx_value=None, n=3, recent_window=10):
    labelled, events, trend = walk(df, n)
    last_idx = len(df) - 1

    def latest(kind):
        labels = [s["label"] for s in labelled if s["type"] == kind and s["label"]]
        return labels[-1] if labels else None

    hl, ll = latest("high"), latest("low")
    if hl == "HH" and ll == "HL":
        sequence = "higher_highs_higher_lows"
    elif hl == "LH" and ll == "LL":
        sequence = "lower_highs_lower_lows"
    elif hl is None or ll is None:
        sequence = "insufficient_swings"
    else:
        sequence = "mixed"

    cons = consolidation(df, atr_value, adx_value)
    recent = events[-1] if events else None
    if recent and recent["type"] == "choch" and last_idx - recent["index"] <= recent_window:
        state = "transition_to_" + recent["direction"]
    elif cons["active"]:
        state = "consolidation"
    elif sequence == "higher_highs_higher_lows":
        state = "trending_up"
    elif sequence == "lower_highs_lower_lows":
        state = "trending_down"
    elif sequence == "insufficient_swings":
        state = "undetermined"
    else:
        state = "mixed"

    return {
        "state": state,
        "sequence": sequence,
        "bias_from_events": trend,
        "consolidation": cons,
        "recent_swings": [
            {"time": s["time"], "price": round(s["price"], 6),
             "type": s["type"], "label": s["label"]}
            for s in labelled[-6:]
        ],
        "events": [
            {"type": e["type"], "direction": e["direction"],
             "level": round(e["level"], 6), "time": e["time"],
             "candles_ago": last_idx - e["index"]}
            for e in events[-6:]
        ],
        "note": "Calculated from confirmed swings and candle closes. Labels describe "
                "past structure and are not predictions.",
    }