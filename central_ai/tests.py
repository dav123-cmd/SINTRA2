from django.test import TestCase

# Create your tests here.
from datetime import datetime, timezone as tz
import time
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

from django.utils import timezone

from accounts.models import User
from brokers.models import Order, Position
from market_data.models import Tick
from django.test import SimpleTestCase, TestCase

from core.models import ServiceStatus, SystemControl
from market_data.models import Candle

from .brain import production_forecasts, run_cycle
from .decision import compact_analysis, decide
from .models import AIState, Decision, StateTransition
from .state import StateError, set_state

NOW = datetime(2026, 12, 23, 14, 0, tzinfo=tz.utc)  # a Wednesday, market open
BASE = 1_800_000_000


def row(tf="M15", status="candidate", direction="bullish", score=80.0,
        regime="trending_up", style="day_trading", vol="normal", cost_pts=20,
        reasons=None, quality="high"):
    return {"timeframe": tf, "status": status, "direction": direction, "score": score,
            "quality": quality, "regime": regime, "style_hint": style, "volatility": vol,
            "components": [{"name": "Cost efficiency", "points": cost_pts, "max": 20, "detail": ""},
                           {"name": "Market structure", "points": 20, "max": 20, "detail": ""}],
            "reasons": reasons or []}


def scan_data(rows, closed=False, econ="clear"):
    return {"results": rows, "market": {"closed": closed, "open_sessions": ["London"]},
            "economic_risk": econ, "alignment": {"label": "aligned_bullish"},
            "spread_used": 0.00008}


def fc(predicted, tf="M15"):
    return {tf: {"direction": {"predicted": predicted, "confidence": 0.6,
                               "horizon": 4, "model": "m v1"}}}


class DecideTests(SimpleTestCase):
    def test_buy_and_sell(self):
        r = decide(scan_data([row()]), {}, {})
        self.assertEqual((r["action"], r["strategy"], r["timeframe"]), ("BUY", "day_trading", "M15"))
        self.assertFalse(r["edge_validated"])
        self.assertIn("no validated predictive evidence", r["explanation"])
        s = decide(scan_data([row(direction="bearish", regime="trending_down")]), {}, {})
        self.assertEqual(s["action"], "SELL")

    def test_hard_gates_give_no_trade(self):
        self.assertEqual(decide(scan_data([row()], closed=True), {}, {})["action"], "NO_TRADE")
        self.assertEqual(decide(scan_data([row()], econ="blocked"), {}, {})["action"], "NO_TRADE")
        self.assertEqual(decide(scan_data([]), {}, {})["action"], "NO_TRADE")
        rej = row(status="rejected", reasons=["Stored candles are stale."])
        r = decide(scan_data([rej]), {}, {})
        self.assertEqual(r["action"], "NO_TRADE")
        self.assertIn("stale", r["explanation"])

    def test_unknown_event_risk_is_hold_and_caution_is_noted(self):
        self.assertEqual(decide(scan_data([row()], econ="unknown"), {}, {})["action"], "HOLD")
        r = decide(scan_data([row()], econ="caution"), {}, {})
        self.assertEqual(r["action"], "BUY")
        self.assertIn("caution", r["explanation"].lower())

    def test_no_bias_and_low_score_and_regime_mismatch_hold(self):
        nb = row(status="no_bias", direction=None, score=None, regime="ranging")
        self.assertEqual(decide(scan_data([nb]), {}, {})["action"], "HOLD")
        self.assertEqual(decide(scan_data([row(score=55.0)]), {}, {})["action"], "HOLD")
        r = decide(scan_data([row(regime="ranging")]), {}, {})
        self.assertEqual(r["action"], "HOLD")
        self.assertIn("regime", r["explanation"])

    def test_ineligible_scalp_falls_through_to_next_candidate(self):
        rows = [row(tf="M5", style="scalping", score=90.0, cost_pts=10), row(tf="M15", score=70.0)]
        r = decide(scan_data(rows), {}, {})
        self.assertEqual((r["action"], r["timeframe"]), ("BUY", "M15"))
        self.assertEqual(len(r["skipped"]), 1)
        self.assertIn("M5", r["skipped"][0])

    def test_scalp_allowed_when_costs_are_good(self):
        r = decide(scan_data([row(tf="M5", style="scalping", score=90.0)]), {}, {})
        self.assertEqual((r["action"], r["strategy"]), ("BUY", "scalping"))

    def test_production_forecast_conflict_agreement_and_flat(self):
        d = scan_data([row()])
        r = decide(d, {}, fc(-1))
        self.assertEqual(r["action"], "HOLD")
        self.assertIn("conflicts", r["explanation"])
        r = decide(d, {}, fc(1))
        self.assertEqual((r["action"], r["edge_validated"]), ("BUY", True))
        r = decide(d, {}, fc(0))
        self.assertEqual((r["action"], r["edge_validated"]), ("BUY", False))

    def test_compact_analysis_handles_missing_data(self):
        self.assertEqual(compact_analysis({"error": "x"}), {"available": False, "reason": "x"})


class StateMachineTests(TestCase):
    def test_transitions_are_recorded_in_order(self):
        self.assertEqual(AIState.get().state, "INITIALIZING")
        set_state("CONNECTING", "a")
        set_state("MONITORING", "b")
        self.assertEqual(list(StateTransition.objects.values_list("from_state", "to_state")),
                         [("INITIALIZING", "CONNECTING"), ("CONNECTING", "MONITORING")])

    def test_illegal_transition_is_refused(self):
        with self.assertRaises(StateError):
            set_state("EXECUTING")
        self.assertEqual(AIState.get().state, "INITIALIZING")
        self.assertEqual(StateTransition.objects.count(), 0)

    def test_error_from_anywhere_and_recovery_path(self):
        set_state("CONNECTING")
        set_state("ERROR", "boom")
        with self.assertRaises(StateError):
            set_state("MONITORING")
        set_state("INITIALIZING")
        self.assertEqual(AIState.get().state, "INITIALIZING")

    def test_same_state_updates_detail_only(self):
        set_state("CONNECTING", "one")
        set_state("CONNECTING", "two")
        self.assertEqual(AIState.get().detail, "two")
        self.assertEqual(StateTransition.objects.count(), 1)

    def test_emergency_stop_rules(self):
        ctrl = SystemControl.get()
        ctrl.emergency_stop = True
        ctrl.save()
        set_state("CONNECTING")
        set_state("EMERGENCY_STOP", "stop")
        with self.assertRaises(StateError):
            set_state("ERROR")
        with self.assertRaises(StateError):
            set_state("INITIALIZING")  # flag still on
        ctrl.emergency_stop = False
        ctrl.save()
        set_state("INITIALIZING")
        self.assertEqual(AIState.get().state, "INITIALIZING")


class CycleTests(TestCase):
    def setUp(self):
        Candle.objects.create(symbol="frxEURUSD", timeframe="M15", open_time=BASE,
                              open=1.1, high=1.1, low=1.1, close=1.1)
        ServiceStatus.objects.create(name="market_data", state="operational", last_heartbeat=NOW)

    def cycle(self, data):
        return run_cycle("frxEURUSD", NOW, scan_fn=lambda s, n: data)

    def test_cycle_records_buy_and_walks_the_states(self):
        d = self.cycle(scan_data([row()]))
        self.assertEqual((d.action, d.strategy, d.timeframe, d.base_time),
                         ("BUY", "day_trading", "M15", BASE))
        self.assertTrue(d.recommendation_only)
        self.assertFalse(d.edge_validated)
        self.assertEqual((d.risk_status, d.execution_status), ("not_assessed", "not_executed"))
        self.assertEqual(len(d.decision_id), 32)
        self.assertEqual(list(StateTransition.objects.values_list("to_state", flat=True)),
                         ["CONNECTING", "MONITORING", "SCANNING", "ANALYSING",
                          "PREDICTING", "EVALUATING", "MONITORING"])

    def test_one_decision_per_candle_and_action(self):
        self.assertIsNotNone(self.cycle(scan_data([row()])))
        self.assertIsNone(self.cycle(scan_data([row()])))
        self.assertEqual(Decision.objects.count(), 1)
        self.assertIsNotNone(self.cycle(scan_data([row(score=40.0)])))  # HOLD is a new action
        self.assertEqual(Decision.objects.count(), 2)

    def test_closed_market_is_recorded_as_no_trade_and_idle(self):
        d = self.cycle(scan_data([row()], closed=True))
        self.assertEqual(d.action, "NO_TRADE")
        self.assertEqual(AIState.get().state, "IDLE")

    def test_emergency_stop_halts_decisions(self):
        ctrl = SystemControl.get()
        ctrl.emergency_stop = True
        ctrl.save()
        self.assertIsNone(self.cycle(scan_data([row()])))
        self.assertEqual(AIState.get().state, "EMERGENCY_STOP")
        self.assertEqual(Decision.objects.count(), 0)
        ctrl.emergency_stop = False
        ctrl.save()
        self.assertIsNotNone(self.cycle(scan_data([row()])))
        self.assertEqual(AIState.get().state, "MONITORING")

    def test_failure_goes_to_error_and_recovers(self):
        def boom(symbol, now):
            raise RuntimeError("scanner down")
        self.assertIsNone(run_cycle("frxEURUSD", NOW, scan_fn=boom))
        self.assertEqual(AIState.get().state, "ERROR")
        self.assertIn("scanner down", AIState.get().detail)
        self.assertIsNotNone(self.cycle(scan_data([row()])))
        self.assertEqual(AIState.get().state, "MONITORING")

    def test_waits_in_connecting_without_a_live_feed(self):
        ServiceStatus.objects.all().delete()
        self.assertIsNone(self.cycle(scan_data([row()])))
        self.assertEqual(AIState.get().state, "CONNECTING")
        self.assertEqual(Decision.objects.count(), 0)

    def test_decisions_are_immutable(self):
        d = self.cycle(scan_data([row()]))
        d.action = "SELL"
        with self.assertRaises(RuntimeError):
            d.save()
        with self.assertRaises(RuntimeError):
            d.delete()

    def test_no_production_forecasts_when_none_exist(self):
        self.assertEqual(production_forecasts("frxEURUSD", "M15", BASE), {})

from .engines import engine_map
from .models import EngineEvent


def ev(age, ok=True):
    return SimpleNamespace(ok=ok, created_at=NOW - timedelta(seconds=age),
                           detail="d", duration_ms=5)


class EngineMapTests(SimpleTestCase):
    def test_statuses_come_from_events_only(self):
        last = {"market_scanner": ev(30), "technical_analysis": ev(400),
                "multi_timeframe": ev(10, ok=False)}
        out = {e["key"]: e for e in engine_map(last, NOW)}
        self.assertEqual(out["market_scanner"]["status"], "active")
        self.assertEqual(out["technical_analysis"]["status"], "idle")
        self.assertEqual(out["multi_timeframe"]["status"], "failed")
        self.assertEqual(out["liquidity"]["status"], "no_activity")
        for k in ("risk", "execution", "performance"):
            self.assertEqual(out[k]["status"], "no_activity")
            self.assertIsNone(out[k]["last_time"])
        self.assertEqual(out["market_scanner"]["age_seconds"], 30)


class EngineEventTests(TestCase):
    def setUp(self):
        Candle.objects.create(symbol="frxEURUSD", timeframe="M15", open_time=BASE,
                              open=1.1, high=1.1, low=1.1, close=1.1)
        ServiceStatus.objects.create(name="market_data", state="operational", last_heartbeat=NOW)

    def test_cycle_logs_one_event_per_working_engine_and_none_for_pending(self):
        run_cycle("frxEURUSD", NOW, scan_fn=lambda s, n: scan_data([row()]))
        self.assertEqual(
            set(EngineEvent.objects.values_list("engine", flat=True)),
            {"market_scanner", "multi_timeframe", "economic", "technical_analysis",
             "market_structure", "liquidity", "prediction", "strategy"})
        self.assertTrue(all(EngineEvent.objects.values_list("ok", flat=True)))

    def test_failure_logs_a_failed_event_for_the_failing_step(self):
        def boom(symbol, now):
            raise RuntimeError("scanner down")
        run_cycle("frxEURUSD", NOW, scan_fn=boom)
        e = EngineEvent.objects.get()
        self.assertEqual(e.engine, "market_scanner")
        self.assertFalse(e.ok)
        self.assertIn("scanner down", e.detail)

    def test_emergency_stop_logs_no_engine_activity(self):
        ctrl = SystemControl.get()
        ctrl.emergency_stop = True
        ctrl.save()
        run_cycle("frxEURUSD", NOW, scan_fn=lambda s, n: scan_data([row()]))
        self.assertEqual(EngineEvent.objects.count(), 0)


class ApiTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("own", password="x", role="owner")

    def test_all_endpoints_require_login(self):
        for url in ("/api/ai/overview/", "/api/ai/engines/", "/api/ai/state/",
                    "/api/ai/decisions/"):
            self.assertIn(self.client.get(url).status_code, (401, 403))

    def test_overview_never_invents_account_figures(self):
        self.client.force_login(self.owner)
        d = self.client.get("/api/ai/overview/").json()
        self.assertFalse(d["account"]["available"])
        self.assertIsNone(d["pending_orders"])
        self.assertIsNone(d["pending_approvals"])
        self.assertEqual((d["mode"], d["broker"]["state"]), ("paper", "none"))
        self.assertEqual(d["market_data"]["state"], "no_ticks")
        self.assertEqual(d["paper"]["open_positions"], 0)
        self.assertIn("Central AI is not running (start run_brain).", d["alerts"])

    def test_paper_figures_and_stale_prices(self):
        self.client.force_login(self.owner)

        def pos(status="open", **kw):
            o = Order.objects.create(
                broker="paper", is_paper=True, symbol="frxEURUSD", side="buy",
                volume=Decimal("0.10"), status="filled", origin="manual",
                fill_price=Decimal("1.10000"))
            return Position.objects.create(
                order=o, is_paper=True, symbol="frxEURUSD", side="buy",
                volume=Decimal("0.10"), open_price=Decimal("1.10000"),
                origin="manual", status=status, **kw)

        pos()
        pos(status="closed", realized_pnl=Decimal("5.00"), closed_at=timezone.now(),
            close_price=Decimal("1.10500"))
        d = self.client.get("/api/ai/overview/").json()
        self.assertEqual(d["paper"]["open_positions"], 1)
        self.assertIsNone(d["paper"]["unrealized"])
        self.assertEqual(d["paper"]["realized_today"], 5.0)
        Tick.objects.create(symbol="frxEURUSD", epoch=int(time.time()),
                            bid=Decimal("1.10100"), ask=Decimal("1.10120"),
                            quote=Decimal("1.10110"))
        d = self.client.get("/api/ai/overview/").json()
        self.assertAlmostEqual(d["paper"]["unrealized"], 10.0, places=4)
        self.assertEqual(d["market_data"]["state"], "live")

    def test_stalled_service_raises_an_alert(self):
        self.client.force_login(self.owner)
        ServiceStatus.objects.create(name="market_data", state="operational",
                                     last_heartbeat=timezone.now() - timedelta(minutes=5))
        d = self.client.get("/api/ai/overview/").json()
        self.assertIn("market_data stopped reporting.", d["alerts"])

    def test_engines_endpoint(self):
        self.client.force_login(self.owner)
        EngineEvent.objects.create(engine="market_scanner", detail="Scanned 5 timeframes")
        d = self.client.get("/api/ai/engines/").json()
        by = {e["key"]: e for e in d["engines"]}
        self.assertEqual(by["market_scanner"]["status"], "active")
        self.assertEqual(by["risk"]["status"], "no_activity")
        self.assertEqual(by["performance"]["status"], "no_activity")
        self.assertEqual(by["liquidity"]["status"], "no_activity")
        self.assertEqual(d["last_event_id"], EngineEvent.objects.first().id)

    def test_decision_list_filter_and_detail(self):
        self.client.force_login(self.owner)
        for i, act in enumerate(("BUY", "HOLD")):
            Decision.objects.create(
                decision_id=str(i) * 32, symbol="frxEURUSD", timeframe="M15",
                base_time=i, action=act, explanation="e", reasons=["r"], evidence={})
        self.assertEqual(len(self.client.get("/api/ai/decisions/").json()), 2)
        buys = self.client.get("/api/ai/decisions/?action=BUY").json()
        self.assertEqual([d["action"] for d in buys], ["BUY"])
        self.assertEqual(self.client.get("/api/ai/decisions/?action=NOPE").status_code, 400)
        self.assertEqual(self.client.get("/api/ai/decisions/?limit=x").status_code, 400)
        detail = self.client.get("/api/ai/decisions/" + "0" * 32 + "/").json()
        self.assertEqual((detail["action"], detail["risk_status"]), ("BUY", "not_assessed"))
        self.assertEqual(self.client.get("/api/ai/decisions/" + "9" * 32 + "/").status_code, 404)