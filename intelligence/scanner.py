from datetime import timezone as dt_tz

from django.utils import timezone

from . import indicators as ind
from .economic import economic_snapshot
from .engine import full_snapshot, load_candles
from .mtf import TF_ORDER, combine, recent_spread, summarise

SCAN_TIMEFRAMES = ["M5", "M15", "M30", "H1", "H4"]
STEP = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800,
        "H1": 3600, "H4": 14400, "D1": 86400, "W1": 604800}
STYLE = {"M1": "scalping", "M5": "scalping", "M15": "day_trading",
         "M30": "day_trading", "H1": "day_trading", "H4": "swing"}
REGIMES = {
    "trending_up": "trending_up", "trending_down": "trending_down",
    "consolidation": "ranging", "transition_to_up": "transition",
    "transition_to_down": "transition", "mixed": "mixed",
    "undetermined": "undetermined",
}
STALE_AFTER_CANDLES = 3


def market_sessions(now):
    now = now.astimezone(dt_tz.utc)
    d, h = now.weekday(), now.hour
    if d == 5 or (d == 4 and h >= 21) or (d == 6 and h < 21):
        return [], True
    s = []
    if h >= 21 or h < 6:
        s.append("Sydney")
    if h < 9:
        s.append("Tokyo")
    if 7 <= h < 16:
        s.append("London")
    if 12 <= h < 21:
        s.append("New York")
    return s, False


def regime_of(state):
    return REGIMES.get(state, "undetermined")


def volatility_label(atr_series):
    vals = atr_series.dropna().tail(200)
    if len(vals) < 50:
        return None
    pct = float((vals <= vals.iloc[-1]).mean())
    return "high" if pct >= 0.75 else "low" if pct <= 0.25 else "normal"


def higher_agreement(per_tf, tf, direction):
    higher = [per_tf[t] for t in TF_ORDER[TF_ORDER.index(tf) + 1:]
              if per_tf.get(t, {}).get("available")]
    if not higher:
        return None
    agree = sum(1 for s in higher if s["bias"] == direction)
    against = sum(1 for s in higher if s["bias"] not in (direction, "neutral"))
    return (agree - against) / len(higher)


def quality_of(score, econ_risk):
    q = "high" if score >= 70 else "medium" if score >= 50 else "low"
    if econ_risk == "unknown" and q == "high":
        q = "medium"  # cannot be rated top quality while event risk is unknown
    return q


def _c(name, points, maximum, detail):
    return {"name": name, "points": round(points, 1), "max": maximum, "detail": detail}


def evaluate(tf, per_tf, suitability, vol, candle_age, econ_risk, market_closed):
    s = per_tf.get(tf, {})
    base = {"timeframe": tf, "style_hint": STYLE.get(tf), "volatility": vol,
            "event_risk_unknown": econ_risk == "unknown"}
    if not s.get("available"):
        return {**base, "status": "no_data", "direction": None, "score": None,
                "quality": None, "regime": None, "components": [],
                "reasons": [s.get("reason", "No data.")]}

    direction = None if s["bias"] == "neutral" else s["bias"]
    reasons = []
    if market_closed:
        reasons.append("Market is closed.")
    if candle_age is not None and candle_age > STALE_AFTER_CANDLES * STEP[tf]:
        reasons.append(f"Stored candles are stale ({round(candle_age / 60)} min old).")
    if econ_risk == "blocked":
        reasons.append("High-impact event window is active.")
    cost = suitability.get(tf, {})
    if cost.get("rating") == "poor":
        reasons.append("Spread takes too large a share of a typical candle.")

    result = {**base, "direction": direction, "regime": regime_of(s["structure"]),
              "components": [], "score": None, "quality": None}
    if direction is None:
        return {**result, "status": "no_bias",
                "reasons": ["No directional bias on this timeframe."] + reasons}

    up = direction == "bullish"
    comps = []
    agree = higher_agreement(per_tf, tf, direction)
    if agree is None:
        comps.append(_c("Higher-timeframe agreement", 0, 35, "No higher timeframe data."))
    else:
        comps.append(_c("Higher-timeframe agreement", 35 * max(0.0, agree), 35,
                        f"Agreement {agree:+.2f} across higher timeframes."))
    match, trans = ("trending_up", "transition_to_up") if up else \
        ("trending_down", "transition_to_down")
    st = s["structure"]
    pts = 20 if st == match else 12 if st == trans else 5 if st in ("consolidation", "mixed") else 0
    comps.append(_c("Market structure", pts, 20, f"State: {st}."))
    adx = s.get("adx")
    pts = 15 if adx is not None and adx >= 25 else 8 if adx is not None and adx >= 20 else 0
    comps.append(_c("Trend strength", pts, 15, "ADX n/a." if adx is None else f"ADX {adx:.0f}."))
    rating = cost.get("rating", "unknown")
    comps.append(_c("Cost efficiency", {"good": 20, "acceptable": 10}.get(rating, 0), 20,
                    f"Spread/ATR rating: {rating}."))
    comps.append(_c("Volatility", {"normal": 10, "high": 5, "low": 3}.get(vol, 0), 10,
                    f"Volatility vs recent history: {vol or 'unknown'}."))
    if econ_risk == "caution":
        comps.append(_c("Medium-impact event window", -10, 0, "Penalty applied."))

    score = max(0.0, round(sum(c["points"] for c in comps), 1))
    return {**result, "components": comps, "score": score,
            "quality": quality_of(score, econ_risk),
            "status": "rejected" if reasons else "candidate", "reasons": reasons}


def scan(symbol, now=None, timeframes=SCAN_TIMEFRAMES):
    now = (now or timezone.now()).astimezone(dt_tz.utc)
    per_tf, vols, ages = {}, {}, {}
    for tf in TF_ORDER:
        df = load_candles(symbol, tf, 500)
        snap = full_snapshot(df)
        per_tf[tf] = summarise(snap)
        vols[tf] = volatility_label(ind.atr(df)) if len(df) >= 60 else None
        ages[tf] = (now.timestamp() - snap["last_candle_time"]
                    if "last_candle_time" in snap else None)
    spread = recent_spread(symbol)
    mtf = combine(per_tf, spread)
    eco = economic_snapshot(symbol, now)
    open_sessions, closed = market_sessions(now)
    rows = [evaluate(tf, per_tf, mtf["suitability"], vols[tf], ages[tf], eco["risk"], closed)
            for tf in timeframes]
    order = {"candidate": 0, "rejected": 1, "no_bias": 2, "no_data": 3}
    rows.sort(key=lambda r: (order[r["status"]], -(r["score"] or 0)))
    return {
        "symbol": symbol, "scanned_at": now.isoformat(),
        "market": {"closed": closed, "open_sessions": open_sessions},
        "economic_risk": eco["risk"], "alignment": mtf["alignment"],
        "spread_used": spread, "results": rows,
        "note": "Scores are a transparent checklist of calculated observations. The "
                "weights and cut-offs are conventions, not validated values. A high "
                "score means conditions look orderly, not that a trade will win.",
    }