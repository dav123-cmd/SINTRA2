import uuid
from datetime import datetime
import time
from django.db import IntegrityError, transaction
from django.utils import timezone
from performance.learning import maybe_learn
from core.models import ServiceStatus, SystemControl
from intelligence.engine import full_snapshot, load_candles
from intelligence.scanner import market_sessions, scan
from market_data.models import Candle, Tick
from ml_lab.models import Forecast, VolForecast
from execution.pipeline import submit_decision
from .telemetry import log_engine
from .decision import compact_analysis, decide
from .models import AIState, Decision,EngineEvent,Decision
from .state import set_state

FEED_MAX_AGE = 30


def latest_base_time(symbol, timeframe):
    t = (Candle.objects.filter(symbol=symbol, timeframe=timeframe)
         .order_by("-open_time").values_list("open_time", flat=True).first())
    return int(t) if t else 0


def current_quote(symbol, now_epoch):
    t = Tick.objects.filter(symbol=symbol).order_by("-epoch").first()
    if t and now_epoch - t.epoch <= FEED_MAX_AGE:
        return float(t.bid), float(t.ask), float(t.ask - t.bid)
    return None, None, None


def production_forecasts(symbol, timeframe, base_time):
    """Forecasts for the current candle from models that are in production now."""
    out = {}
    f = (Forecast.objects.filter(symbol=symbol, timeframe=timeframe, mode="production",
                                 base_time=base_time, model_version__stage="production")
         .select_related("model_version").order_by("-created_at").first())
    if f:
        out["direction"] = {"predicted": f.predicted, "confidence": round(f.confidence, 3),
                            "horizon": f.horizon,
                            "model": f"{f.model_version.name} v{f.model_version.version}"}
    v = (VolForecast.objects.filter(symbol=symbol, timeframe=timeframe, mode="production",
                                    base_time=base_time, model_version__stage="production")
         .select_related("model_version").order_by("-created_at").first())
    if v:
        out["volatility"] = {"q10": round(v.q10, 2), "q50": round(v.q50, 2),
                             "q90": round(v.q90, 2), "horizon": v.horizon,
                             "model": f"{v.model_version.name} v{v.model_version.version}"}
    return out


def emergency_gate():
    if SystemControl.get().emergency_stop:
        set_state("EMERGENCY_STOP", "Emergency stop is active.")
        return True
    return False


def ensure_ready(now):
    st = AIState.get().state
    if st in ("ERROR", "EMERGENCY_STOP"):
        set_state("INITIALIZING", "Restarting after " + st.lower().replace("_", " "))
        st = "INITIALIZING"
    if st == "INITIALIZING":
        set_state("CONNECTING", "Checking market data feed")
        st = "CONNECTING"
    if st == "CONNECTING":
        if market_sessions(now)[1]:
            set_state("IDLE", "Market is closed")
            return True
        hb = ServiceStatus.objects.filter(name="market_data", state="operational").first()
        if hb and hb.last_heartbeat and (now - hb.last_heartbeat).total_seconds() <= FEED_MAX_AGE:
            set_state("MONITORING", "Market data feed is live")
            return True
        set_state("CONNECTING", "Waiting for the market data feed (run collect_ticks)")
        return False
    return True


def record_decision(symbol, now, data, result, analyses, forecasts):
    tf = result["timeframe"]
    bid, ask, spread = current_quote(symbol, now.timestamp())
    evidence = {
        "scan": {"scanned_at": data.get("scanned_at"), "market": data["market"],
                 "economic_risk": data["economic_risk"], "alignment": data["alignment"],
                 "spread_used": data.get("spread_used"), "rows": data["results"]},
        "analysis": analyses.get(tf), "forecasts": forecasts.get(tf, {}),
        "skipped": result["skipped"],
    }
    try:
        with transaction.atomic():
            return Decision.objects.create(
                decision_id=uuid.uuid4().hex, symbol=symbol, timeframe=tf,
                base_time=latest_base_time(symbol, tf), bid=bid, ask=ask, spread=spread,
                regime=result["regime"], strategy=result["strategy"],
                action=result["action"], direction=result["direction"],
                score=result["score"], quality=result["quality"],
                explanation=result["explanation"], reasons=result["reasons"],
                evidence=evidence, edge_validated=result["edge_validated"])
    except IntegrityError:
        return None  # this candle already has a decision with this action


def run_cycle(symbol="frxEURUSD", now=None, scan_fn=scan):
    now = now or timezone.now()
    if emergency_gate():
        return None
    if not ensure_ready(now):
        return None
    if AIState.get().state not in ("MONITORING", "IDLE"):
        return None
    step = "performance"
    try:
        maybe_learn(AIState.get().state, now)
        step = "market_scanner"
        set_state("SCANNING", "Scanning timeframes")
        t = time.monotonic()
        data = scan_fn(symbol, now)
        rows = data["results"]
        log_engine("market_scanner", f"Scanned {len(rows)} timeframes", t)
        log_engine("multi_timeframe", f"Alignment: {data['alignment']['label']}")
        log_engine("economic", f"Event risk: {data['economic_risk']}")

        step = "technical_analysis"
        set_state("ANALYSING", "Analysing candidate timeframes")
        t = time.monotonic()
        cands = [r["timeframe"] for r in rows if r["status"] == "candidate"]
        tfs = cands or ([rows[0]["timeframe"]] if rows else [])
        analyses = {tf: compact_analysis(full_snapshot(load_candles(symbol, tf, 500)))
                    for tf in tfs}
        log_engine("technical_analysis", f"Analysed {', '.join(tfs) or 'nothing'}", t)
        first = next((a for a in analyses.values() if a.get("available")), None)
        step = "market_structure"
        log_engine("market_structure",
                   f"State: {first['market_structure']['state']}" if first
                   else "No data to analyse")
        step = "liquidity"
        log_engine("liquidity",
                   f"Recent sweeps: {len(first['liquidity']['sweeps'])}" if first
                   else "No data to analyse")

        step = "prediction"
        set_state("PREDICTING", "Looking up production forecasts")
        forecasts = {tf: production_forecasts(symbol, tf, latest_base_time(symbol, tf))
                     for tf in tfs}
        found = sum(1 for f in forecasts.values() if f)
        log_engine("prediction",
                   f"Production forecasts found for {found} of {len(tfs)} timeframes")
        if emergency_gate():
            return None

        step = "strategy"
        set_state("EVALUATING", "Selecting strategy and deciding")
        result = decide(data, analyses, forecasts)
        decision = record_decision(symbol, now, data, result, analyses, forecasts)
        log_engine("strategy", f"{result['action']} on {result['timeframe']}"
                   + (f", {result['strategy'].replace('_', ' ')}" if result["strategy"] else ""))

        if decision is not None and decision.action in ("BUY", "SELL"):
            step = "risk"
            submit_decision(decision, now)

        closed = data["market"]["closed"]
        set_state("IDLE" if closed else "MONITORING",
                  f"Last decision: {result['action']} on {result['timeframe']}")
        return decision
    except Exception as exc:
        try:
            log_engine(step, f"{type(exc).__name__}: {exc}", ok=False)
        except Exception:
            pass
        set_state("ERROR", f"{type(exc).__name__}: {exc}")
        return None


