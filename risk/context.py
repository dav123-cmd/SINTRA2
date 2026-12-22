from datetime import timezone as dt_tz

import pandas as pd
from django.conf import settings as dj_settings

from brokers.models import Position
from core.models import SystemControl
from intelligence import indicators as ind
from intelligence.economic import economic_snapshot
from intelligence.engine import load_candles
from intelligence.scanner import STEP
from market_data.models import Tick
from terminal.constants import ALLOWED_SYMBOLS, TIMEFRAMES

from .engine import CONTRACT_SIZE
from .models import RiskVerdict


def open_positions(is_paper):
    if not is_paper:
        return []  # no live position source exists yet
    return [{"symbol": r["symbol"], "side": r["side"], "volume": float(r["volume"]),
             "open_price": float(r["open_price"]),
             "stop_loss": None if r["stop_loss"] is None else float(r["stop_loss"])}
            for r in Position.objects.filter(is_paper=True, status="open")
            .values("symbol", "side", "volume", "open_price", "stop_loss")]


def pending_approvals(is_paper, now):
    rows = RiskVerdict.objects.filter(approved=True, is_paper=is_paper,
                                      expires_at__gt=now, use__isnull=True)
    return [{"symbol": r["symbol"], "side": r["side"], "decision_id": r["decision_id"],
             "notional": float(r["notional"] or 0), "risk_money": float(r["risk_money"] or 0)}
            for r in rows.values("symbol", "side", "decision_id", "notional", "risk_money")]


def latest_ticks(symbols, now_epoch):
    out = {}
    for sym in symbols:
        t = Tick.objects.filter(symbol=sym).order_by("-epoch").first()
        if t:
            out[sym] = {"bid": float(t.bid), "ask": float(t.ask), "age": now_epoch - t.epoch}
    return out


def paper_account(s, now, positions, ticks):
    """Paper account: starting balance plus realised and open paper P&L.
    Returns (account, reason). Never estimates when a price is missing."""
    start = float(s.paper_starting_balance)
    day = now.astimezone(dt_tz.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    closed = Position.objects.filter(is_paper=True, status="closed",
                                     realized_pnl__isnull=False).order_by("closed_at")
    running, sod, realized_today, peak = start, start, 0.0, start
    for pos in closed:
        pnl = float(pos.realized_pnl)
        running += pnl
        peak = max(peak, running)
        if pos.closed_at is not None and pos.closed_at >= day:
            realized_today += pnl
        else:
            sod += pnl
    unreal = 0.0
    for p in positions:
        t = ticks.get(p["symbol"])
        if t is None or t["age"] > s.max_tick_age_seconds:
            return None, f"An open {p['symbol']} position cannot be marked to market without a fresh price."
        price = t["bid"] if p["side"] == "buy" else t["ask"]
        direction = 1 if p["side"] == "buy" else -1
        unreal += (price - p["open_price"]) * direction * p["volume"] * CONTRACT_SIZE
    equity = running + unreal
    if equity <= 0 or sod <= 0:
        return None, "Paper equity is not positive."
    return {"balance": running, "equity": equity, "start_of_day_equity": sod,
            "peak_equity": peak, "realized_today": realized_today, "unrealized": unreal}, ""


def build_context(p, s, now):
    ctrl = SystemControl.get()
    opens = open_positions(p.is_paper)
    ticks = latest_ticks({p.symbol} | {x["symbol"] for x in opens}, now.timestamp())
    if p.is_paper:
        acct, reason = paper_account(s, now, opens, ticks)
    else:
        acct, reason = None, "No live broker account is connected, so there is no verified equity."

    atr, candle_age = None, None
    if p.symbol in ALLOWED_SYMBOLS and p.timeframe in TIMEFRAMES:
        df = load_candles(p.symbol, p.timeframe, 200)
        if len(df) >= 30:
            v = ind.atr(df).iloc[-1]
            if not pd.isna(v):
                atr = float(v)
            candle_age = now.timestamp() - (int(df["open_time"].iloc[-1]) + STEP[p.timeframe])
    try:
        econ = economic_snapshot(p.symbol, now)
    except Exception:
        econ = {"risk": "unknown", "calendar_status": "error"}
    approved_ids = (set(RiskVerdict.objects.filter(approved=True, purpose="gate",
                                                   decision_id=p.decision_id)
                        .values_list("decision_id", flat=True)) if p.decision_id else set())
    return {
        "now": now, "emergency_stop": ctrl.emergency_stop,
        "live_env_enabled": dj_settings.LIVE_TRADING_ENABLED,
        "live_authorised": ctrl.live_trading_authorised,
        "account": acct, "account_reason": reason, "tick": ticks.get(p.symbol),
        "atr": atr, "candle_age": candle_age, "econ": econ, "open_positions": opens,
        "pending": pending_approvals(p.is_paper, now), "approved_decision_ids": approved_ids,
    }