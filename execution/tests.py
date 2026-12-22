from django.test import TestCase

# Create your tests here.
import time
from datetime import timedelta
from decimal import Decimal

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from accounts.models import AuditLog, User
from brokers.models import Position
from brokers.paper import PaperBroker
from central_ai.brain import run_cycle
from central_ai.models import AIState, Decision, EngineEvent, StateTransition
from core.models import ServiceStatus, SystemControl
from intelligence.models import EconomicEvent
from market_data.models import Candle, Tick
from risk.engine import Proposal
from risk.models import ApprovalUse, RiskVerdict
from risk.service import RiskError, consume_approval, evaluate

from .models import ExecutionEvent, ExecutionSettings, ExecutionSettingsChange, TradeRequest
from .monitor import check_positions, emergency_sweep, trigger_for
from .pipeline import submit_decision
from .service import ExecError, decide_request, execute_verdict, expire_requests, update_settings
from .trail import lifecycle


class TriggerTests(SimpleTestCase):
    def test_long_exits_at_the_bid(self):
        self.assertEqual(trigger_for("buy", 1.0986, 1.1031, 1.0985, 1.0986), "stop_loss")
        self.assertEqual(trigger_for("buy", 1.0986, 1.1031, 1.1031, 1.1032), "take_profit")
        self.assertIsNone(trigger_for("buy", 1.0986, 1.1031, 1.1020, 1.1031))  # ask touching is not enough

    def test_short_exits_at_the_ask(self):
        self.assertEqual(trigger_for("sell", 1.1015, 1.0970, 1.1014, 1.1015), "stop_loss")
        self.assertEqual(trigger_for("sell", 1.1015, 1.0970, 1.0969, 1.0970), "take_profit")
        self.assertIsNone(trigger_for("sell", 1.1015, 1.0970, 1.1000, 1.1001))

    def test_missing_levels_and_ties(self):
        self.assertIsNone(trigger_for("buy", None, None, 1.0, 1.0))
        self.assertEqual(trigger_for("buy", 1.10, 1.09, 1.095, 1.096), "stop_loss")


class ExecBase(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.owner = User.objects.create_user("own", password="x", role="owner")
        self.analyst = User.objects.create_user("ana", password="x", role="analyst")
        last_open = (int(self.now.timestamp()) // 900) * 900 - 900
        Candle.objects.bulk_create([
            Candle(symbol="frxEURUSD", timeframe="M15", open_time=last_open - 900 * i,
                   open=1.1, high=1.1005, low=1.0995, close=1.1, source="t") for i in range(60)])
        Tick.objects.create(symbol="frxEURUSD", epoch=int(self.now.timestamp()),
                            bid=Decimal("1.10000"), ask=Decimal("1.10010"),
                            quote=Decimal("1.10005"))
        EconomicEvent.objects.create(provider="csv", external_id="1", title="x", currency="USD",
                                     impact="low", scheduled_at=self.now + timedelta(days=3))
        AIState.get()
        AIState.objects.filter(pk=1).update(state="EVALUATING")

    def set_mode(self, mode, **extra):
        s = ExecutionSettings.get()
        s.mode = mode
        for k, v in extra.items():
            setattr(s, k, v)
        s.save()

    def decision(self, n="a", action="BUY"):
        return Decision.objects.create(
            decision_id=n * 32, symbol="frxEURUSD", timeframe="M15", base_time=1,
            action=action, strategy="day_trading", explanation="setup ok",
            reasons=["r"], evidence={})

    def move_price(self, bid, ask, plus=1):
        Tick.objects.create(symbol="frxEURUSD", epoch=int(time.time()) + plus,
                            bid=Decimal(str(bid)), ask=Decimal(str(ask)),
                            quote=Decimal(str(round((bid + ask) / 2, 5))))

    def emergency(self, on=True):
        c = SystemControl.get()
        c.emergency_stop = on
        c.save()

    def gate_verdict(self, decision_id="g1"):
        return evaluate(Proposal(symbol="frxEURUSD", side="buy", timeframe="M15",
                                 origin="sintra_automated", decision_id=decision_id), self.now)

    def open_position(self, side="buy", stop="1.0986", tp="1.1031"):
        return PaperBroker().submit_market_order(
            self.owner, "frxEURUSD", side, Decimal("0.10"), stop_loss=Decimal(stop),
            take_profit=Decimal(tp), origin="manual")


class SettingsTests(ExecBase):
    def test_owner_only_note_required_and_validation(self):
        with self.assertRaises(ExecError):
            update_settings(self.analyst, {"mode": "approval"}, "x")
        with self.assertRaises(ExecError):
            update_settings(self.owner, {"mode": "approval"}, "  ")
        with self.assertRaises(ExecError):
            update_settings(self.owner, {"mode": "live"}, "bad")
        with self.assertRaises(ExecError):
            update_settings(self.owner, {"approval_window_minutes": 0}, "bad")
        with self.assertRaises(ExecError):
            update_settings(self.owner, {"max_auto_orders_per_hour": True}, "bad")
        with self.assertRaises(ExecError):
            update_settings(self.owner, {"nonsense": 1}, "unknown")
        self.assertEqual(ExecutionSettingsChange.objects.count(), 0)

    def test_auto_needs_explicit_confirmation_and_changes_are_logged(self):
        with self.assertRaises(ExecError):
            update_settings(self.owner, {"mode": "auto_paper"}, "go")
        self.assertEqual(ExecutionSettings.get().mode, "off")
        update_settings(self.owner, {"mode": "auto_paper"}, "go", confirm_auto=True)
        self.assertEqual(ExecutionSettings.get().mode, "auto_paper")
        self.assertEqual(ExecutionSettingsChange.objects.get().new_value, "auto_paper")
        self.assertTrue(AuditLog.objects.filter(action="execution_settings_changed").exists())

    def test_events_are_immutable(self):
        e = ExecutionEvent.objects.create(kind="x", detail="y")
        e.detail = "z"
        with self.assertRaises(RuntimeError):
            e.save()
        with self.assertRaises(RuntimeError):
            e.delete()


class PipelineTests(ExecBase):
    def test_off_mode_and_non_trade_actions_do_nothing(self):
        self.assertIsNone(submit_decision(self.decision(), self.now))
        self.set_mode("approval")
        self.assertIsNone(submit_decision(self.decision("b", "HOLD"), self.now))
        self.assertEqual(TradeRequest.objects.count(), 0)
        self.assertEqual(AIState.get().state, "EVALUATING")

    def test_approval_mode_queues_a_preview_that_cannot_trade(self):
        self.set_mode("approval")
        r = submit_decision(self.decision(), self.now)
        self.assertEqual(r.status, "pending_owner")
        self.assertEqual(r.preview["volume"], 0.33)
        self.assertEqual(r.expires_at, self.now + timedelta(minutes=10))
        pv = RiskVerdict.objects.get(verdict_id=r.preview_verdict_id)
        self.assertEqual(pv.purpose, "preview")
        with self.assertRaises(RiskError):
            consume_approval(pv.verdict_id, "x", self.now)
        self.assertEqual(Position.objects.count(), 0)
        states = list(StateTransition.objects.values_list("to_state", flat=True))
        self.assertEqual(states, ["WAITING_FOR_RISK_APPROVAL", "WAITING_FOR_OWNER_APPROVAL",
                                  "MONITORING"])
        self.assertEqual(AIState.get().state, "MONITORING")
        self.assertIn("queued_for_owner", ExecutionEvent.objects.values_list("kind", flat=True))

    def test_risk_rejection_is_recorded_and_ends_the_request(self):
        self.set_mode("approval")
        self.emergency()
        r = submit_decision(self.decision(), self.now)
        self.assertEqual(r.status, "risk_rejected")
        self.assertIn("emergency_stop", r.detail)
        self.assertFalse(RiskVerdict.objects.get(verdict_id=r.preview_verdict_id).approved)
        lc = lifecycle(r.decision_id)
        self.assertEqual((lc["risk_status"], lc["approval_status"], lc["execution_status"]),
                         ("rejected", "not_requested", "not_executed"))
        self.assertEqual(Position.objects.count(), 0)

    def test_auto_mode_executes_exactly_what_risk_approved(self):
        self.set_mode("auto_paper")
        r = submit_decision(self.decision(), self.now)
        self.assertEqual(r.status, "executed", r.detail)
        pos = Position.objects.get()
        self.assertEqual((pos.origin, pos.order.origin), ("sintra_automated", "sintra_automated"))
        self.assertTrue(pos.is_paper)
        self.assertEqual(pos.volume, Decimal("0.33"))
        self.assertEqual(pos.stop_loss, Decimal("1.0986"))
        self.assertEqual(pos.take_profit, Decimal("1.1031"))
        self.assertEqual(pos.open_price, Decimal("1.1001"))
        self.assertIsNone(pos.order.created_by)
        self.assertEqual(ApprovalUse.objects.count(), 1)
        self.assertEqual(r.position_id, pos.pk)
        states = list(StateTransition.objects.values_list("to_state", flat=True))
        self.assertEqual(states, ["WAITING_FOR_RISK_APPROVAL", "EXECUTING",
                                  "MONITORING_POSITION", "MONITORING"])
        self.assertTrue({"risk", "execution"} <= set(
            EngineEvent.objects.values_list("engine", flat=True)))
        lc = lifecycle(r.decision_id)
        self.assertEqual((lc["approval_status"], lc["execution_status"], lc["outcome"]),
                         ("not_required", "executed_paper", "open"))

    def test_auto_mode_is_blocked_by_emergency_stop(self):
        self.set_mode("auto_paper")
        self.emergency()
        r = submit_decision(self.decision(), self.now)
        self.assertEqual(r.status, "risk_rejected")
        self.assertEqual(Position.objects.count(), 0)

    def test_auto_mode_hourly_cap(self):
        self.set_mode("auto_paper", max_auto_orders_per_hour=1)
        TradeRequest.objects.create(decision_id="z" * 32, symbol="frxEURUSD", side="buy",
                                    timeframe="M15", mode="auto_paper", status="executed")
        r = submit_decision(self.decision("b"), self.now)
        self.assertEqual(r.status, "rate_limited")
        self.assertEqual(RiskVerdict.objects.count(), 0)
        self.assertEqual(Position.objects.count(), 0)

    def test_one_request_per_decision(self):
        self.set_mode("approval")
        d = self.decision()
        self.assertIsNotNone(submit_decision(d, self.now))
        AIState.objects.filter(pk=1).update(state="EVALUATING")
        self.assertIsNone(submit_decision(d, self.now))
        self.assertEqual(TradeRequest.objects.count(), 1)


class ApprovalFlowTests(ExecBase):
    def queue(self, n="a"):
        self.set_mode("approval")
        return submit_decision(self.decision(n), self.now)

    def test_owner_approval_executes_with_fresh_risk_terms(self):
        r = self.queue()
        req = decide_request(r.pk, self.owner, True, "looks right", self.now)
        self.assertEqual(req.status, "executed", req.detail)
        pos = req.position
        self.assertEqual((pos.origin, pos.order.origin), ("owner_approved", "owner_approved"))
        self.assertEqual((pos.volume, pos.stop_loss), (Decimal("0.33"), Decimal("1.0986")))
        self.assertEqual(pos.order.created_by, self.owner)
        gate = RiskVerdict.objects.get(verdict_id=req.verdict_id)
        self.assertEqual((gate.purpose, gate.origin), ("gate", "owner_approved"))
        self.assertTrue(ApprovalUse.objects.filter(verdict=gate).exists())
        kinds = list(ExecutionEvent.objects.values_list("kind", flat=True))
        self.assertIn("owner_approved", kinds)
        self.assertIn("executed", kinds)
        self.assertTrue(AuditLog.objects.filter(action="trade_request_approved").exists())
        lc = lifecycle(req.decision_id)
        self.assertEqual((lc["approval_status"], lc["execution_status"]), ("approved", "executed_paper"))

    def test_only_the_owner_and_only_once(self):
        r = self.queue()
        with self.assertRaises(ExecError):
            decide_request(r.pk, self.analyst, True, "", self.now)
        decide_request(r.pk, self.owner, True, "", self.now)
        with self.assertRaises(ExecError):
            decide_request(r.pk, self.owner, True, "", self.now)
        self.assertEqual(Position.objects.count(), 1)

    def test_rejecting_does_not_trade(self):
        r = self.queue()
        req = decide_request(r.pk, self.owner, False, "no", self.now)
        self.assertEqual((req.status, req.decided_by), ("rejected_by_owner", self.owner))
        self.assertEqual(Position.objects.count(), 0)
        self.assertEqual(lifecycle(req.decision_id)["approval_status"], "rejected")

    def test_expired_request_cannot_be_approved(self):
        r = self.queue()
        late = self.now + timedelta(minutes=11)
        self.assertEqual(decide_request(r.pk, self.owner, True, "", late).status, "expired")
        self.assertEqual(Position.objects.count(), 0)
        self.assertEqual(expire_requests(late), 0)

    def test_sweep_expires_old_requests(self):
        self.queue()
        self.assertEqual(expire_requests(self.now + timedelta(minutes=11)), 1)
        self.assertEqual(TradeRequest.objects.get().status, "expired")

    def test_risk_is_checked_again_at_approval(self):
        r = self.queue()
        self.move_price(1.0990, 1.1010)  # a 20 pip spread appears after queueing
        req = decide_request(r.pk, self.owner, True, "", self.now)
        self.assertEqual(req.status, "risk_rejected")
        self.assertIn("spread", req.detail)
        self.assertEqual(Position.objects.count(), 0)
        self.assertIn("risk_rejected_at_approval", ExecutionEvent.objects.values_list("kind", flat=True))

    def test_emergency_stop_blocks_approval(self):
        r = self.queue()
        self.emergency()
        req = decide_request(r.pk, self.owner, True, "", self.now)
        self.assertEqual(req.status, "cancelled")
        self.assertEqual(Position.objects.count(), 0)


class ExecuteVerdictTests(ExecBase):
    def test_slippage_beyond_the_approved_limit_is_refused_and_approval_is_burned(self):
        v = self.gate_verdict()
        RiskVerdict.objects.filter(pk=v.pk).update(entry_reference=1.0990)
        v.refresh_from_db()
        pos, err = execute_verdict(v, None, "sintra_automated", now=self.now)
        self.assertIsNone(pos)
        self.assertIn("Slippage", err)
        self.assertEqual(Position.objects.count(), 0)
        self.assertEqual(ApprovalUse.objects.count(), 1)

    def test_approval_works_once(self):
        v = self.gate_verdict()
        pos, err = execute_verdict(v, None, "sintra_automated", now=self.now)
        self.assertIsNotNone(pos, err)
        again, err = execute_verdict(v, None, "sintra_automated", now=self.now)
        self.assertIsNone(again)
        self.assertIn("already been used", err)
        self.assertEqual(Position.objects.count(), 1)

    def test_volume_that_cannot_be_stored_exactly_is_refused_before_use(self):
        v = self.gate_verdict()
        RiskVerdict.objects.filter(pk=v.pk).update(volume=0.333)
        v.refresh_from_db()
        pos, err = execute_verdict(v, None, "sintra_automated", now=self.now)
        self.assertIsNone(pos)
        self.assertIn("volume", err.lower())
        self.assertEqual(ApprovalUse.objects.count(), 0)

    def test_rejected_verdict_has_no_order_terms(self):
        self.emergency()
        v = self.gate_verdict()
        pos, err = execute_verdict(v, None, "sintra_automated", now=self.now)
        self.assertIsNone(pos)
        self.assertEqual(Position.objects.count(), 0)


class MonitorTests(ExecBase):
    def test_stop_loss_closes_at_the_market(self):
        pos = self.open_position()
        self.move_price(1.0985, 1.0986)
        res = check_positions(time.time())
        self.assertEqual(res["closed"], 1)
        pos.refresh_from_db()
        self.assertEqual((pos.status, pos.close_price), ("closed", Decimal("1.0985")))
        self.assertLess(pos.realized_pnl, 0)
        e = ExecutionEvent.objects.get(kind="closed")
        self.assertIn("stop loss", e.detail)
        self.assertEqual(e.position_id, pos.pk)

    def test_take_profit_closes_in_profit(self):
        pos = self.open_position()
        self.move_price(1.1032, 1.1033)
        self.assertEqual(check_positions(time.time())["closed"], 1)
        pos.refresh_from_db()
        self.assertGreater(pos.realized_pnl, 0)

    def test_short_stop_uses_the_ask(self):
        pos = self.open_position("sell", stop="1.1015", tp="1.0970")
        self.move_price(1.1014, 1.1015)
        self.assertEqual(check_positions(time.time())["closed"], 1)
        pos.refresh_from_db()
        self.assertEqual(pos.close_price, Decimal("1.1015"))

    def test_nothing_happens_between_the_levels(self):
        self.open_position()
        self.move_price(1.1010, 1.1011)
        res = check_positions(time.time())
        self.assertEqual((res["closed"], res["no_price"]), (0, 0))
        self.assertEqual(Position.objects.get().status, "open")

    def test_stale_prices_are_reported_not_guessed(self):
        self.open_position()
        Tick.objects.all().delete()
        Tick.objects.create(symbol="frxEURUSD", epoch=int(time.time()) - 100,
                            bid=Decimal("1.0900"), ask=Decimal("1.0901"), quote=Decimal("1.09005"))
        res = check_positions(time.time())
        self.assertEqual((res["closed"], res["no_price"]), (0, 1))
        self.assertEqual(Position.objects.get().status, "open")


class EmergencyTests(ExecBase):
    def test_pending_requests_are_cancelled(self):
        self.set_mode("approval")
        submit_decision(self.decision(), self.now)
        self.emergency()
        out = emergency_sweep()
        self.assertEqual(out["cancelled"], 1)
        self.assertEqual(TradeRequest.objects.get().status, "cancelled")
        self.assertEqual(emergency_sweep()["cancelled"], 0)

    def test_hold_policy_keeps_positions_and_stops_still_protect(self):
        pos = self.open_position()
        self.emergency()
        out = emergency_sweep()
        self.assertEqual((out["policy"], out["closed"]), ("hold", 0))
        pos.refresh_from_db()
        self.assertEqual(pos.status, "open")
        self.move_price(1.0985, 1.0986)
        self.assertEqual(check_positions(time.time())["closed"], 1)

    def test_close_all_policy_closes_positions(self):
        update_settings(self.owner, {"emergency_policy": "close_all"}, "test")
        pos = self.open_position()
        self.emergency()
        out = emergency_sweep(time.time())
        self.assertEqual(out["closed"], 1)
        pos.refresh_from_db()
        self.assertEqual(pos.status, "closed")
        self.assertIn("emergency close all", ExecutionEvent.objects.get(kind="closed").detail)

    def test_close_all_without_fresh_price_waits(self):
        update_settings(self.owner, {"emergency_policy": "close_all"}, "test")
        self.open_position()
        Tick.objects.all().delete()
        self.emergency()
        out = emergency_sweep(time.time())
        self.assertEqual((out["closed"], out["no_price"]), (0, 1))

    def test_no_effect_without_emergency_stop(self):
        self.open_position()
        self.assertEqual(emergency_sweep()["policy"], None)


class BrainIntegrationTests(ExecBase):
    def test_a_brain_cycle_creates_a_queued_request(self):
        AIState.objects.filter(pk=1).update(state="INITIALIZING")
        ServiceStatus.objects.create(name="market_data", state="operational",
                                     last_heartbeat=self.now)
        self.set_mode("approval")
        row = {"timeframe": "M15", "status": "candidate", "direction": "bullish", "score": 80.0,
               "quality": "high", "regime": "trending_up", "style_hint": "day_trading",
               "volatility": "normal", "reasons": [],
               "components": [{"name": "Cost efficiency", "points": 20, "max": 20, "detail": ""}]}
        data = {"results": [row], "market": {"closed": False, "open_sessions": ["London"]},
                "economic_risk": "clear", "alignment": {"label": "aligned_bullish"},
                "spread_used": 0.0001}
        d = run_cycle("frxEURUSD", self.now, scan_fn=lambda s, n: data)
        self.assertEqual(d.action, "BUY")
        req = TradeRequest.objects.get()
        self.assertEqual((req.decision_id, req.status), (d.decision_id, "pending_owner"))
        states = list(StateTransition.objects.values_list("to_state", flat=True))
        self.assertIn("WAITING_FOR_RISK_APPROVAL", states)
        self.assertIn("WAITING_FOR_OWNER_APPROVAL", states)
        self.assertEqual(AIState.get().state, "MONITORING")


class ApiTests(ExecBase):
    def test_login_required(self):
        self.assertIn(self.client.get("/api/exec/overview/").status_code, (401, 403))

    def test_overview_and_decide(self):
        self.client.force_login(self.owner)
        o = self.client.get("/api/exec/overview/").json()
        self.assertEqual((o["settings"]["mode"], o["monitor"]["running"], o["pending"]), ("off", False, []))
        self.set_mode("approval")
        r = submit_decision(self.decision(), self.now)
        o = self.client.get("/api/exec/overview/").json()
        self.assertEqual(o["pending"][0]["id"], r.pk)
        self.assertEqual(o["pending"][0]["preview"]["volume"], 0.33)
        bad = self.client.post(f"/api/exec/requests/{r.pk}/decide/", {"approve": "yes"},
                               content_type="application/json")
        self.assertEqual(bad.status_code, 400)
        ok = self.client.post(f"/api/exec/requests/{r.pk}/decide/", {"approve": True},
                              content_type="application/json")
        self.assertEqual((ok.status_code, ok.json()["status"]), (200, "executed"))

    def test_analyst_cannot_decide(self):
        self.set_mode("approval")
        r = submit_decision(self.decision(), self.now)
        self.client.force_login(self.analyst)
        resp = self.client.post(f"/api/exec/requests/{r.pk}/decide/", {"approve": True},
                                content_type="application/json")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(TradeRequest.objects.get().status, "pending_owner")