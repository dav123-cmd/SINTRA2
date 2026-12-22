import time

from central_ai.state import set_state
from central_ai.telemetry import log_engine

from .service import learning_due, refresh


def maybe_learn(prev_state, now):
    """Called by the brain at the start of a cycle. Enters LEARNING_FROM_RESULTS only
    when there are new results, recomputes the report, and returns to the previous state."""
    due, why = learning_due(now)
    if not due:
        return None
    set_state("LEARNING_FROM_RESULTS", why)
    started = time.monotonic()
    snap = None
    try:
        snap = refresh(now)
        ev = snap.report["evidence"]
        log_engine("performance",
                   f"{ev['closed_trades']} closed trades, {ev['counterfactual_resolved']} "
                   f"resolved rejected setups, {ev['direction_forecasts_evaluated']} "
                   "evaluated forecasts", started)
    except Exception as exc:
        log_engine("performance", f"{type(exc).__name__}: {exc}", started, ok=False)
    set_state(prev_state, "Performance snapshot finished")
    return snap