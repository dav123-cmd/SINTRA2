import math
from dataclasses import dataclass
from typing import Optional

from intelligence.scanner import STEP
from terminal.constants import ALLOWED_SYMBOLS, TIMEFRAMES

CONTRACT_SIZE = 100000.0
UNPROTECTED_RISK_PCT = 1.0   # assumed risk of an open position that has no stop (convention)
MIN_STOP_SPREADS = 3.0       # a stop closer than this many spreads is noise (convention)
MAX_STOP_ATR = 6.0           # a stop wider than this many ATR is rejected (convention)
CANDLE_STALE_STEPS = 3
ORIGINS = {"sintra_automated", "owner_approved", "manual"}
NUMERIC = ["stop_loss", "reward_risk", "sizing", "daily_loss", "drawdown",
           "total_risk", "leverage", "margin"]


@dataclass
class Proposal:
    symbol: str
    side: str
    timeframe: str
    origin: str
    is_paper: bool = True
    strategy: str = ""
    decision_id: str = ""
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None


def pair(symbol):
    s = symbol[3:] if symbol.startswith("frx") else symbol
    return s[:3].upper(), s[3:].upper()


def pip_size(symbol):
    return 0.01 if pair(symbol)[1] == "JPY" else 0.0001


def floor_step(x, step):
    if x <= 0:
        return 0.0
    return round(math.floor(x / step + 1e-9) * step, 6)


def slippage_ok(symbol, side, reference, fill, max_pips):
    """Adverse slippage only; a better fill is never penalised."""
    adverse = (fill - reference) if side == "buy" else (reference - fill)
    pips = adverse / pip_size(symbol)
    return pips <= max_pips + 1e-9, round(pips, 2)


def exposure(equity, positions, pending):
    notional = sum(x["volume"] * CONTRACT_SIZE * x["open_price"] for x in positions)
    notional += sum(x["notional"] for x in pending)
    risk = sum(x["risk_money"] for x in pending)
    unprotected = 0
    for x in positions:
        if x.get("stop_loss") is None:
            unprotected += 1
            risk += equity * UNPROTECTED_RISK_PCT / 100
        else:
            risk += abs(x["open_price"] - x["stop_loss"]) * x["volume"] * CONTRACT_SIZE
    return {"notional": notional, "open_risk": risk, "unprotected": unprotected}


def assess(p, s, ctx):
    checks, adjustments, snap = [], [], {}
    pip = pip_size(p.symbol)

    def add(name, ok, detail):
        checks.append({"name": name, "passed": bool(ok), "detail": detail})

    def skip(names, why):
        for n in names:
            add(n, False, "Not evaluated: " + why)

    add("emergency_stop", not ctx["emergency_stop"],
        "Emergency stop is active." if ctx["emergency_stop"] else "Not active.")

    problems = []
    if p.side not in ("buy", "sell"):
        problems.append("side must be buy or sell")
    if p.origin not in ORIGINS:
        problems.append("unknown origin")
    if p.symbol not in ALLOWED_SYMBOLS:
        problems.append("symbol is not supported")
    elif pair(p.symbol)[1] != "USD":
        problems.append("only USD-quoted pairs are supported (no currency conversion yet)")
    if p.timeframe not in TIMEFRAMES:
        problems.append("unknown timeframe")
    valid = not problems
    add("proposal_valid", valid, "; ".join(problems) or "Proposal is well formed.")

    if p.is_paper:
        add("trading_mode", True, "Paper trade.")
    else:
        missing = []
        if not ctx["live_env_enabled"]:
            missing.append("live trading is disabled in the environment")
        if not ctx["live_authorised"]:
            missing.append("the owner has not authorised live trading")
        add("trading_mode", not missing, ("Live blocked: " + "; ".join(missing) + ".")
            if missing else "Live trading is enabled and authorised.")

    acct = ctx["account"]
    add("account", acct is not None,
        f"Paper account equity {acct['equity']:.2f} USD." if acct
        else (ctx["account_reason"] or "Account unavailable."))

    tick = ctx["tick"]
    tick_ok = bool(tick) and tick["age"] <= s.max_tick_age_seconds
    add("market_data", tick_ok,
        "No tick data." if not tick else
        (f"Latest tick is {tick['age']:.0f}s old (limit {s.max_tick_age_seconds}s)."
         if not tick_ok else f"Latest tick is {tick['age']:.0f}s old."))

    atr = ctx["atr"]
    candle_ok = (valid and atr is not None and atr > 0 and ctx["candle_age"] is not None
                 and ctx["candle_age"] <= CANDLE_STALE_STEPS * STEP[p.timeframe])
    add("candle_data", candle_ok,
        "Not evaluated: invalid proposal." if not valid else
        "Not enough stored candles to compute ATR." if atr is None or atr <= 0 else
        f"Latest candle closed {ctx['candle_age'] / 60:.0f} min ago."
        + ("" if candle_ok else " That is too old."))

    spread = None
    if tick_ok and valid:
        spread = tick["ask"] - tick["bid"]
        add("spread", spread / pip <= s.max_spread_pips,
            f"Spread {spread / pip:.1f} pips, limit {s.max_spread_pips}.")
        snap["spread_pips"] = round(spread / pip, 2)
    else:
        skip(["spread"], "no fresh price.")
    if spread is not None and candle_ok:
        add("spread_vs_atr", spread / atr <= s.max_spread_atr_ratio,
            f"Spread is {spread / atr:.2f} of ATR, limit {s.max_spread_atr_ratio}.")
    else:
        skip(["spread_vs_atr"], "price or ATR unavailable.")

    e = ctx["econ"]
    snap["event_risk"] = e["risk"]
    if e["risk"] == "blocked":
        add("economic", False, "A high-impact event window is active for this pair.")
    elif e["risk"] == "caution" and s.block_on_caution_event_risk:
        add("economic", False, "A medium-impact event window is active and caution is set to block.")
    elif e["risk"] == "unknown" and s.block_on_unknown_event_risk:
        add("economic", False, f"Event risk is unknown (calendar {e['calendar_status']}). "
                               "Unknown is not treated as safe.")
    else:
        add("economic", True, f"Event risk: {e['risk']}.")

    opens, pend = ctx["open_positions"], ctx["pending"]
    count = len(opens) + len(pend)
    add("max_positions", count < s.max_open_positions,
        f"{len(opens)} open plus {len(pend)} pending approvals, limit {s.max_open_positions}.")

    issues = []
    if p.decision_id and p.decision_id in ctx["approved_decision_ids"]:
        issues.append("This decision already has an approved risk verdict.")
    for x in pend:
        if x["symbol"] == p.symbol and x["side"] == p.side:
            issues.append("An unexpired approval for the same symbol and direction is waiting to be used.")
            break
    for x in opens:
        if x["symbol"] != p.symbol:
            continue
        if x["side"] == p.side:
            issues.append("A position in the same direction is already open.")
        elif not s.allow_hedging:
            issues.append("An opposite position is open and hedging is not allowed.")
    add("duplicates", not issues, " ".join(issues) or "No duplicate or conflicting position.")

    ex = exposure(acct["equity"], opens, pend) if acct else None
    can_size = valid and acct is not None and tick_ok and candle_ok
    plan = None

    def numeric():
        direction = 1 if p.side == "buy" else -1
        entry = tick["ask"] if p.side == "buy" else tick["bid"]
        supplied = p.stop_loss is not None
        stop = (round(float(p.stop_loss), 5) if supplied
                else round(entry - direction * atr * s.stop_atr_multiple, 5))
        dist = (entry - stop) * direction
        bad = []
        if dist <= 0:
            bad.append("Stop-loss is on the wrong side of the entry price.")
        else:
            if dist < s.min_stop_atr * atr:
                bad.append(f"Stop is {dist / atr:.2f} ATR, below the minimum {s.min_stop_atr}.")
            if dist < MIN_STOP_SPREADS * (tick["ask"] - tick["bid"]):
                bad.append(f"Stop is closer than {MIN_STOP_SPREADS:g} spreads.")
            if dist > MAX_STOP_ATR * atr:
                bad.append(f"Stop is wider than {MAX_STOP_ATR:g} ATR.")
        add("stop_loss", not bad, " ".join(bad) or
            f"Stop {stop:.5f}, {dist / pip:.1f} pips ({dist / atr:.2f} ATR), "
            f"{'supplied' if supplied else 'calculated'}.")
        if bad:
            skip([n for n in NUMERIC if n != "stop_loss"], "the stop-loss is invalid.")
            return None

        tp = (round(float(p.take_profit), 5) if p.take_profit is not None
              else round(entry + direction * dist * s.reward_risk, 5))
        reward = (tp - entry) * direction
        rr = reward / dist
        add("reward_risk", reward > 0 and rr >= s.min_reward_risk - 1e-9,
            f"Take-profit {tp:.5f}, reward:risk {rr:.2f}, minimum {s.min_reward_risk}."
            if reward > 0 else "Take-profit is on the wrong side of the entry price.")
        if not (reward > 0 and rr >= s.min_reward_risk - 1e-9):
            skip([n for n in NUMERIC if n not in ("stop_loss", "reward_risk")],
                 "the take-profit is invalid.")
            return None

        equity = acct["equity"]
        budget = equity * s.risk_per_trade_pct / 100
        caps = {
            "risk budget": budget / (dist * CONTRACT_SIZE),
            "max lot": s.max_lot,
            "leverage limit": (s.max_leverage * equity - ex["notional"]) / (CONTRACT_SIZE * entry),
            "margin limit": (s.max_margin_usage_pct / 100 * equity * s.account_leverage
                             - ex["notional"]) / (CONTRACT_SIZE * entry),
        }
        bind = min(caps, key=caps.get)
        vol = floor_step(caps[bind], s.lot_step)
        sized = vol >= s.min_lot - 1e-9
        add("sizing", sized,
            f"Risk budget {budget:.2f} USD ({s.risk_per_trade_pct}% of equity). Volume limits in lots: "
            + ", ".join(f"{k} {max(v, 0):.3f}" for k, v in caps.items())
            + f". Binding: {bind}. Final {vol} lots (minimum {s.min_lot}).")
        if sized and vol < floor_step(caps["risk budget"], s.lot_step) - 1e-9:
            adjustments.append(f"Volume reduced to {vol} lots by the {bind} "
                               f"(the risk budget alone allowed {caps['risk budget']:.3f}).")

        ev = max(vol, s.min_lot)  # judged at the smallest tradable size when sizing fails
        risk_money = ev * dist * CONTRACT_SIZE
        notional = ev * CONTRACT_SIZE * entry
        loss_today = max(0.0, -(acct["realized_today"] + acct["unrealized"]))
        limit = s.max_daily_loss_pct / 100 * acct["start_of_day_equity"]
        add("daily_loss", loss_today + risk_money <= limit + 1e-9,
            f"Loss today {loss_today:.2f} plus this trade's risk {risk_money:.2f} = "
            f"{loss_today + risk_money:.2f} USD, limit {limit:.2f} ({s.max_daily_loss_pct}% of "
            "start-of-day equity).")
        peak = max(acct["peak_equity"], equity)
        dd = (peak - equity) / peak * 100
        add("drawdown", dd < s.max_drawdown_pct,
            f"Drawdown from peak {dd:.2f}%, limit {s.max_drawdown_pct}%.")
        total = ex["open_risk"] + risk_money
        add("total_risk", total <= s.max_total_risk_pct / 100 * equity + 1e-9,
            f"Open risk {ex['open_risk']:.2f} plus this trade {risk_money:.2f} = {total:.2f} USD "
            f"({total / equity * 100:.2f}% of equity), limit {s.max_total_risk_pct}%."
            + (f" {ex['unprotected']} position(s) without a stop assumed at "
               f"{UNPROTECTED_RISK_PCT:g}% each." if ex["unprotected"] else ""))
        lev = (ex["notional"] + notional) / equity
        add("leverage", lev <= s.max_leverage + 1e-9,
            f"Leverage after this trade {lev:.2f}x, limit {s.max_leverage}x.")
        used = (ex["notional"] + notional) / s.account_leverage
        add("margin", used / equity * 100 <= s.max_margin_usage_pct + 1e-9,
            f"Margin used after this trade {used:.2f} USD ({used / equity * 100:.1f}% of equity), "
            f"limit {s.max_margin_usage_pct}%. Free margin {equity - used:.2f} USD.")
        snap.update({"equity": round(equity, 2), "loss_today": round(loss_today, 2),
                     "drawdown_pct": round(dd, 2), "leverage_after": round(lev, 2)})
        return {"volume": vol, "entry_reference": entry, "stop_loss": stop, "take_profit": tp,
                "risk_money": round(risk_money, 2), "risk_pct": round(risk_money / equity * 100, 3),
                "notional": round(notional, 2), "stop_pips": round(dist / pip, 1),
                "reward_risk": round(rr, 2)}

    if can_size:
        plan = numeric()
    else:
        skip(NUMERIC, "required data is unavailable.")

    approved = all(c["passed"] for c in checks) and plan is not None
    snap["atr"] = atr
    snap["tick_age"] = tick["age"] if tick else None
    snap["open_positions"], snap["pending_approvals"] = len(opens), len(pend)
    return {
        "approved": approved,
        "reasons": [f"{c['name']}: {c['detail']}" for c in checks if not c["passed"]],
        "checks": checks, "adjustments": adjustments, "snapshot": snap,
        "order": ({**plan, "max_slippage_pips": s.max_slippage_pips} if approved else None),
        "proposed": plan,
    }