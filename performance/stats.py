import math

from ml_lab.evaluate import wilson

MIN_TRADES = 30   # conventions, not tested values
MIN_CF = 30
Z = 1.96


def mean_ci(xs):
    """Normal-approximation interval for the mean. Assumes independent observations."""
    n = len(xs)
    if n < 2:
        return None
    m = sum(xs) / n
    var = sum((x - m) ** 2 for x in xs) / (n - 1)
    se = math.sqrt(var / n)
    return [m, m - Z * se, m + Z * se]


def max_drawdown(pnls):
    peak = eq = dd = 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return dd


def verdict(rows, min_n=MIN_TRADES):
    n = len(rows)
    if n < min_n:
        return "too_few_trades", None
    rs = [r["r"] for r in rows if r.get("r") is not None]
    series, unit = (rs, "R") if len(rs) == n else ([r["pnl"] for r in rows], "USD")
    ci = mean_ci(series)
    if ci is None:
        return "too_few_trades", None
    edge = {"unit": unit, "mean": round(ci[0], 4), "ci": [round(ci[1], 4), round(ci[2], 4)]}
    v = "negative_edge" if ci[2] < 0 else "positive_edge" if ci[1] > 0 else "inconclusive"
    return v, edge


def summarize(rows, min_n=MIN_TRADES):
    n = len(rows)
    out = {"trades": n, "min_for_verdict": min_n, "enough_evidence": n >= min_n}
    if n == 0:
        out["verdict"] = "too_few_trades"
        return out
    pnls = [r["pnl"] for r in rows]
    wins = sum(1 for p in pnls if p > 0)
    losses = sum(1 for p in pnls if p < 0)
    gw = sum(p for p in pnls if p > 0)
    gl = -sum(p for p in pnls if p < 0)
    rs = [r["r"] for r in rows if r.get("r") is not None]
    out.update({
        "wins": wins, "win_rate": round(wins / n, 4), "win_rate_ci": wilson(wins, n),
        "net_pnl": round(sum(pnls), 2), "expectancy_usd": round(sum(pnls) / n, 3),
        "profit_factor": round(gw / gl, 3) if gl > 0 else None,
        "avg_win": round(gw / wins, 2) if wins else None,
        "avg_loss": round(gl / losses, 2) if losses else None,
        "max_drawdown_usd": round(max_drawdown(pnls), 2),
        "r_trades": len(rs),
        "expectancy_r": round(sum(rs) / len(rs), 3) if rs else None,
    })
    out["verdict"], out["edge"] = verdict(rows, min_n)
    return out


def group(rows, key):
    buckets = {}
    for r in rows:
        buckets.setdefault(str(key(r)), []).append(r)
    return {k: summarize(v) for k, v in sorted(buckets.items())}


def execution_quality(rows):
    brain = [r for r in rows if r["source"] == "brain"]
    out = {"brain_trades": len(brain), "slippage_trades": 0, "exit_mix": {}}
    if not brain:
        return out
    mix = {}
    for r in brain:
        mix[r["exit_reason"]] = mix.get(r["exit_reason"], 0) + 1
    out["exit_mix"] = mix
    out["stop_share"] = round(mix.get("stop_loss", 0) / len(brain), 4)
    out["mean_duration_min"] = round(sum(r["duration_min"] for r in brain) / len(brain), 1)
    slips = [r["slippage_pips"] for r in brain if r.get("slippage_pips") is not None]
    if slips:
        out.update({
            "slippage_trades": len(slips),
            "mean_slippage_pips": round(sum(slips) / len(slips), 3),
            "max_slippage_pips": round(max(slips), 3),
            "adverse_share": round(sum(1 for s in slips if s > 0) / len(slips), 4)})
    costs = [r["spread_cost"] for r in brain if r.get("spread_cost") is not None]
    if costs:
        out.update({
            "spread_cost_trades": len(costs),
            "total_spread_cost": round(sum(costs), 2),
            "mean_spread_cost": round(sum(costs) / len(costs), 3)})
    return out


def summarize_cf(rows, min_n=MIN_CF):
    """rows: resolved hypotheticals with outcome and r."""
    n = len(rows)
    out = {"resolved": n, "min_for_verdict": min_n}
    if n == 0:
        out["verdict"] = "too_few"
        return out
    rs = [r["r"] for r in rows]
    count = {o: sum(1 for r in rows if r["outcome"] == o) for o in ("target", "stop", "timeout")}
    out.update({
        "mean_r": round(sum(rs) / n, 3),
        "target_share": round(count["target"] / n, 4),
        "stop_share": round(count["stop"] / n, 4),
        "timeout_share": round(count["timeout"] / n, 4),
        "target_ci": wilson(count["target"], n)})
    ci = mean_ci(rs)
    if ci is not None:
        out["mean_r_ci"] = [round(ci[1], 3), round(ci[2], 3)]
    if n < min_n or ci is None:
        out["verdict"] = "too_few"
    else:
        out["verdict"] = ("hypothetical_loss" if ci[2] < 0
                          else "hypothetical_gain" if ci[1] > 0 else "inconclusive")
    return out