from market_data.models import Tick

from .engine import full_snapshot, load_candles

TF_ORDER = ["M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1"]
GROUPS = {
    "lower": ["M1", "M5", "M15"],
    "mid": ["M30", "H1", "H4"],
    "higher": ["D1", "W1"],
}
BIAS_VALUE = {"bullish": 1, "bearish": -1, "neutral": 0}
STRUCTURE_VOTE = {"trending_up": 1, "transition_to_up": 1,
                  "trending_down": -1, "transition_to_down": -1}


def summarise(snap):
    """Reduce one timeframe's snapshot to a directional vote from three
    calculated observations: EMA order, MACD histogram, swing structure."""
    if "error" in snap:
        return {"available": False, "reason": snap["error"]}
    obs = snap["observations"]
    ms = snap["structure"]["market_structure"]
    score = ({"up": 1, "down": -1}.get(obs.get("ema_trend"), 0)
             + {"bullish": 1, "bearish": -1}.get(obs.get("macd_state"), 0)
             + STRUCTURE_VOTE.get(ms["state"], 0))
    bias = "bullish" if score >= 2 else "bearish" if score <= -2 else "neutral"
    return {
        "available": True, "bias": bias, "score": score,
        "adx": snap["indicators"]["adx_14"],
        "trend_strength": obs.get("trend_strength"),
        "structure": ms["state"],
        "atr": snap["indicators"]["atr_14"],
        "close": snap["close"],
    }


def _group_bias(per_tf, tfs):
    total = sum(BIAS_VALUE[per_tf[t]["bias"]] for t in tfs
                if per_tf.get(t, {}).get("available"))
    return "bullish" if total > 0 else "bearish" if total < 0 else "neutral"


def combine(per_tf, spread=None):
    avail = [t for t in TF_ORDER if per_tf.get(t, {}).get("available")]
    bull = sum(1 for t in avail if per_tf[t]["bias"] == "bullish")
    bear = sum(1 for t in avail if per_tf[t]["bias"] == "bearish")

    if not avail:
        label, score = "no_data", None
    elif bull == 0 and bear == 0:
        label, score = "no_directional_bias", 0.0
    elif bear == 0:
        label, score = ("aligned_bullish" if bull == len(avail) else "mostly_bullish"), None
    elif bull == 0:
        label, score = ("aligned_bearish" if bear == len(avail) else "mostly_bearish"), None
    else:
        label, score = "conflicting", None
    if avail:
        score = round((bull - bear) / len(avail), 2)

    groups = {g: _group_bias(per_tf, tfs) for g, tfs in GROUPS.items()}
    conflicts = []
    for a, b in (("higher", "mid"), ("higher", "lower"), ("mid", "lower")):
        if groups[a] != "neutral" and groups[b] != "neutral" and groups[a] != groups[b]:
            conflicts.append(f"{a} timeframes are {groups[a]} but {b} timeframes are {groups[b]}.")

    suitability = {}
    for t in TF_ORDER:
        s = per_tf.get(t, {})
        if not s.get("available"):
            suitability[t] = {"cost_ratio": None, "rating": "unavailable"}
        elif spread is None or not s["atr"]:
            suitability[t] = {"cost_ratio": None, "rating": "unknown"}
        else:
            r = spread / s["atr"]
            suitability[t] = {
                "cost_ratio": round(r, 3),
                "rating": "good" if r <= 0.1 else "acceptable" if r <= 0.25 else "poor",
            }
    return {
        "per_timeframe": per_tf,
        "alignment": {"label": label, "score": score, "bullish": bull,
                      "bearish": bear, "available": len(avail)},
        "groups": groups,
        "conflicts": conflicts,
        "suitability": suitability,
        "note": "Votes come from calculated observations. Suitability is the typical "
                "tick spread divided by ATR (the share of an average candle swing lost "
                "to spread). The 0.1 and 0.25 cut-offs are conventions, not tested values.",
    }


def recent_spread(symbol, n=2000):
    rows = list(Tick.objects.filter(symbol=symbol).order_by("-epoch")
                .values_list("ask", "bid")[:n])
    if not rows:
        return None
    return float(sum(a - b for a, b in rows) / len(rows))


def analyse_mtf(symbol):
    per_tf = {tf: summarise(full_snapshot(load_candles(symbol, tf, 500)))
              for tf in TF_ORDER}
    result = combine(per_tf, recent_spread(symbol))
    result["spread_used"] = recent_spread(symbol)
    return result