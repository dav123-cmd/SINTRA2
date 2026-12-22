ACTIVE_SECONDS = 180  # three one-minute cycles; a convention

ENGINES = [
    {"key": "market_scanner", "label": "Market Scanner", "short": "Scanner"},
    {"key": "technical_analysis", "label": "Technical Analysis", "short": "Technical"},
    {"key": "multi_timeframe", "label": "Multi-Timeframe Engine", "short": "Multi-TF"},
    {"key": "market_structure", "label": "Market Structure Engine", "short": "Structure"},
    {"key": "liquidity", "label": "Liquidity Intelligence", "short": "Liquidity"},
    {"key": "economic", "label": "Economic Intelligence", "short": "Economic"},
    {"key": "prediction", "label": "Prediction Engine", "short": "Prediction"},
    {"key": "strategy", "label": "Strategy Engine", "short": "Strategy"},
    {"key": "risk", "label": "Risk Engine", "short": "Risk"},
    {"key": "execution", "label": "Execution Engine", "short": "Execution"},
    {"key": "performance", "label": "Performance Intelligence", "short": "Performance",
     },
]


def engine_map(last, now):
    """last: engine key -> latest event (or None). Status comes only from stored events."""
    out = []
    for e in ENGINES:
        base = {"key": e["key"], "label": e["label"], "short": e["short"],
                "last_time": None, "age_seconds": None, "duration_ms": None}
        if e.get("pending"):
            out.append({**base, "status": "pending",
                        "detail": f"Not built yet ({e['pending']})."})
            continue
        ev = last.get(e["key"])
        if ev is None:
            out.append({**base, "status": "no_activity", "detail": "No activity recorded yet."})
            continue
        age = (now - ev.created_at).total_seconds()
        status = "failed" if not ev.ok else "active" if age <= ACTIVE_SECONDS else "idle"
        out.append({**base, "status": status, "detail": ev.detail,
                    "last_time": ev.created_at.isoformat(), "age_seconds": round(age),
                    "duration_ms": ev.duration_ms})
    return out