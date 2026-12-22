MIN_SCORE = 60.0  # convention, not a tested value
WORD = {-1: "down", 0: "flat", 1: "up"}


def compact_analysis(snap):
    if "error" in snap:
        return {"available": False, "reason": snap["error"]}
    s = snap["structure"]
    ms = s["market_structure"]
    lq = s.get("liquidity", {})
    ind = snap["indicators"]
    return {
        "available": True, "close": snap["close"],
        "last_candle_time": snap["last_candle_time"],
        "observations": snap["observations"],
        "indicators": {k: ind[k] for k in ("rsi_14", "adx_14", "atr_14", "macd_hist")},
        "market_structure": {"state": ms["state"], "sequence": ms["sequence"],
                             "events": ms["events"][-3:]},
        "levels": {"nearest_support": s["nearest_support"],
                   "nearest_resistance": s["nearest_resistance"],
                   "breakout": s["breakout"]},
        "patterns": s["patterns"],
        "liquidity": {"equal_levels": len(lq.get("equal_levels", [])),
                      "sweeps": lq.get("sweeps", [])[-3:],
                      "open_fair_value_gaps": len(lq.get("fair_value_gaps", [])),
                      "order_blocks": len(lq.get("order_blocks", []))},
    }


def _fmt(row):
    return ", ".join(f"{c['name']} {c['points']:g}/{c['max']}"
                     for c in row.get("components", []) if c["max"])


def _result(action, row, reasons, strategy="", edge=False, skipped=None):
    row = row or {}
    return {
        "action": action, "strategy": strategy,
        "timeframe": row.get("timeframe", "M15"),
        "regime": row.get("regime") or "", "direction": row.get("direction") or "",
        "score": row.get("score"), "quality": row.get("quality") or "",
        "edge_validated": edge, "reasons": reasons, "skipped": skipped or [],
        "explanation": f"{action}. " + " ".join(reasons),
    }


def _eligible(row):
    """Strategy rules. Only trend-following setups exist so far, and every
    threshold here is a convention, not a tested value."""
    tf, d = row["timeframe"], row["direction"]
    want = "trending_up" if d == "bullish" else "trending_down"
    if row["regime"] != want:
        return False, (f"{tf}: regime is {row['regime']}, which does not fit a {d} "
                       "trend-following setup. No range strategy exists yet.")
    if row["style_hint"] == "scalping":
        cost = next((c for c in row["components"] if c["name"] == "Cost efficiency"), None)
        if not cost or cost["points"] < 20:
            return False, f"{tf}: scalping needs spread to ATR rated good."
        if row.get("volatility") == "low":
            return False, f"{tf}: scalping needs volatility above the low range."
    return True, ""


def decide(scan_data, analyses, forecasts):
    rows = scan_data["results"]
    market, econ = scan_data["market"], scan_data["economic_risk"]
    if not rows:
        return _result("NO_TRADE", None, ["The scanner returned no results."])
    top = rows[0]
    if market["closed"]:
        return _result("NO_TRADE", top, ["The forex market is closed."])
    if econ == "blocked":
        return _result("NO_TRADE", top,
                       ["A high-impact economic event window is active for this pair."])

    cands = [r for r in rows if r["status"] == "candidate"]
    if not cands:
        rejected = [r for r in rows if r["status"] == "rejected"]
        if rejected:
            r = rejected[0]
            return _result("NO_TRADE", r, [
                f"{r['timeframe']} was rejected by a safety gate: " + " ".join(r["reasons"])])
        if any(r["status"] == "no_bias" for r in rows):
            return _result("HOLD", top, ["No timeframe shows a directional bias."])
        return _result("NO_TRADE", top, ["No timeframe has enough data to analyse."])

    if econ == "unknown":
        return _result("HOLD", cands[0], [
            "Economic event risk is unknown because no calendar data covers the next "
            "24 hours. Unknown risk is not treated as safe."])

    skipped, chosen = [], None
    for r in cands:
        if r["score"] < MIN_SCORE:
            skipped.append(f"{r['timeframe']}: score {r['score']:g} is below the "
                           f"minimum of {MIN_SCORE:g}.")
            continue
        ok, why = _eligible(r)
        if not ok:
            skipped.append(why)
            continue
        chosen = r
        break
    if chosen is None:
        return _result("HOLD", cands[0],
                       ["No candidate met the strategy rules."] + skipped, skipped=skipped)

    tf, d = chosen["timeframe"], (1 if chosen["direction"] == "bullish" else -1)
    strategy = chosen["style_hint"]
    fc = (forecasts or {}).get(tf, {}).get("direction")
    if fc and fc["predicted"] == -d:
        return _result("HOLD", chosen, [
            f"The {tf} {chosen['direction']} setup conflicts with the production model's "
            f"forecast ({WORD[fc['predicted']]}, confidence {fc['confidence']:.2f})."],
            strategy, skipped=skipped)
    edge = bool(fc and fc["predicted"] == d)
    if edge:
        fc_line = (f"The production model agrees ({WORD[fc['predicted']]}, "
                   f"confidence {fc['confidence']:.2f}).")
    elif fc:
        fc_line = (f"The production model forecasts {WORD[fc['predicted']]}, so it does "
                   "not confirm a move.")
    else:
        fc_line = ("No production direction forecast exists for this timeframe, so no "
                   "validated predictive evidence supports this proposal.")
    reasons = [
        f"{tf} shows a {chosen['direction']} setup scoring {chosen['score']:g} "
        f"({chosen['quality']}): {_fmt(chosen)}.",
        f"Strategy: {strategy.replace('_', ' ')}, from the {tf} timeframe in a "
        f"{chosen['regime'].replace('_', ' ')} regime.",
        fc_line,
    ]
    if econ == "caution":
        reasons.append("Economic risk is caution: a medium-impact event window is active.")
    reasons.append("This is a proposal only. The risk engine has not assessed it "
                   "and nothing is executed.")
    return _result("BUY" if d == 1 else "SELL", chosen, reasons, strategy, edge, skipped)