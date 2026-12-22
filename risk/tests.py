from django.test import TestCase

# Create your tests here.
import time
from datetime import datetime, timedelta, timezone as tz
from decimal import Decimal
from types import SimpleNamespace

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from accounts.models import AuditLog, User
from brokers.models import Order, Position
from core.models import SystemControl
from intelligence.models import EconomicEvent
from market_data.models import Candle, Tick

from .context import paper_account
from .engine import (CONTRACT_SIZE, Proposal, assess, exposure, floor_step,
                     slippage_ok)
from .limits import DEFAULTS, validate
from .models import ApprovalUse, RiskSettingsChange, RiskVerdict
from .service import (RiskError, consume_approval, evaluate, monitor,
                      update_settings)

NOW = datetime(2026, 12, 23, 14, 0, tzinfo=tz.utc)


def S(**kw):
    return SimpleNamespace(**{**DEFAULTS, **kw})


def acct(**kw):
    a = {"equity": 10000.0, "balance": 10000.0, "start_of_day_equity": 10000.0,
         "peak_equity": 10000.0, "realized_today": 0.0, "unrealized": 0.0}
    a.update(kw)
    return a


def ctx(**kw):
    c = {"now": NOW, "emergency_stop": False, "live_env_enabled": False,
         "live_authorised": False, "account": acct(), "account_reason": "",
         "tick": {"bid": 1.1000, "ask": 1.1001, "age": 2.0}, "atr": 0.0010,
         "candle_age": 100.0, "econ": {"risk": "clear", "calendar_status": "ok"},
         "open_positions": [], "pending": [], "approved_decision_ids": set()}
    c.update(kw)
    return c


def prop(**kw):
    d = dict(symbol="frxEURUSD", side="buy", timeframe="M15", origin="sintra_automated")
    d.update(kw)
    return Proposal(**d)


def pos(symbol="frxGBPUSD", side="buy", volume=0.01, price=1.25, stop=1.24):
    return {"symbol": symbol, "side": side, "volume": volume,
            "open_price": price, "stop_loss": stop}


def failed(r):
    return {c["name"] for c in r["checks"] if not c["passed"]}


class HelperTests(SimpleTestCase):
    def test_contract_size_matches_paper_broker(self):
        from brokers.paper import CONTRACT_SIZE as PAPER
        self.assertEqual(CONTRACT_SIZE, float(PAPER))

    def test_floor_step(self):
        self.assertEqual(floor_step(0.3333, 0.01), 0.33)
        self.assertEqual(floor_step(0.07, 0.01), 0.07)
        self.assertEqual(floor_step(0.0099, 0.01), 0.0)
        self.assertEqual(floor_step(-1, 0.01), 0.0)

    def test_slippage(self):
        self.assertEqual(slippage_ok("frxEURUSD", "buy", 1.1001, 1.1003, 1.0)[0], False)
        self.assertEqual(slippage_ok("frxEURUSD", "buy", 1.1001, 1.1002, 1.0)[0], True)
        self.assertEqual(slippage_ok("frxEURUSD", "sell", 1.1000, 1.0998, 1.0)[0], False)
        self.assertEqual(slippage_ok("frxEURUSD", "buy", 1.1001, 1.0990, 1.0)[0], True)

    def test_exposure_assumes_risk_for_positions_without_stops(self):
        ex = exposure(10000.0, [pos(stop=None), pos(stop=1.2495)],
                      [{"notional": 5000.0, "risk_money": 20.0}])
        self.assertAlmostEqual(ex["open_risk"], 100 + 0.5 + 20, places=6)
        self.assertEqual(ex["unprotected"], 1)
        self.assertAlmostEqual(ex["notional"], 2 * 1250.0 + 5000.0, places=4)

    def test_hard_limits_and_relations(self):
        self.assertEqual(validate(dict(DEFAULTS)), [])
        self.assertTrue(validate({**DEFAULTS, "risk_per_trade_pct": 5.0}))
        self.assertTrue(validate({**DEFAULTS, "max_total_risk_pct": 0.2}))
        self.assertTrue(validate({**DEFAULTS, "min_lot": 2.0}))


class AssessTests(SimpleTestCase):
    def test_baseline_buy_is_approved_with_sized_order(self):
        r = assess(prop(), S(), ctx())
        self.assertTrue(r["approved"], r["reasons"])
        o = r["order"]
        self.assertEqual(o["volume"], 0.33)
        self.assertAlmostEqual(o["stop_loss"], 1.0986, places=5)
        self.assertAlmostEqual(o["take_profit"], 1.1031, places=5)
        self.assertAlmostEqual(o["risk_money"], 49.5, places=1)
        self.assertEqual(o["max_slippage_pips"], 1.0)
        self.assertEqual(failed(r), set())

    def test_sell_stop_is_above_entry(self):
        r = assess(prop(side="sell"), S(), ctx())
        self.assertTrue(r["approved"])
        self.assertAlmostEqual(r["order"]["stop_loss"], 1.1015, places=5)
        self.assertAlmostEqual(r["order"]["take_profit"], 1.0970, places=5)

    def test_emergency_stop_and_invalid_inputs(self):
        self.assertEqual(failed(assess(prop(), S(), ctx(emergency_stop=True))), {"emergency_stop"})
        r = assess(prop(side="hold", symbol="frxGBPUSD"), S(), ctx())
        self.assertIn("proposal_valid", failed(r))
        self.assertIn("Not evaluated", [c for c in r["checks"] if c["name"] == "sizing"][0]["detail"])

    def test_wide_spread_rejects(self):
        r = assess(prop(), S(), ctx(tick={"bid": 1.1000, "ask": 1.1003, "age": 2.0}))
        self.assertTrue({"spread", "spread_vs_atr"} <= failed(r))
        self.assertFalse(r["approved"])

    def test_stale_data_rejects_and_skips_numeric_checks(self):
        r = assess(prop(), S(), ctx(tick={"bid": 1.1, "ask": 1.1001, "age": 120.0}))
        self.assertIn("market_data", failed(r))
        self.assertIn("sizing", failed(r))
        r = assess(prop(), S(), ctx(candle_age=99999.0))
        self.assertIn("candle_data", failed(r))
        r = assess(prop(), S(), ctx(atr=None))
        self.assertIn("candle_data", failed(r))

    def test_stop_and_target_validation(self):
        self.assertIn("stop_loss", failed(assess(prop(stop_loss=1.1050), S(), ctx())))
        self.assertIn("stop_loss", failed(assess(prop(stop_loss=1.0999), S(), ctx())))  # too tight
        self.assertIn("stop_loss", failed(assess(prop(stop_loss=1.0), S(), ctx())))     # too wide
        self.assertIn("reward_risk", failed(assess(prop(take_profit=1.1016), S(), ctx())))
        ok = assess(prop(stop_loss=1.0980, take_profit=1.1035), S(), ctx())
        self.assertTrue(ok["approved"], ok["reasons"])

    def test_economic_rules(self):
        blocked = ctx(econ={"risk": "blocked", "calendar_status": "ok"})
        self.assertIn("economic", failed(assess(prop(), S(), blocked)))
        unknown = ctx(econ={"risk": "unknown", "calendar_status": "no_data"})
        self.assertIn("economic", failed(assess(prop(), S(), unknown)))
        self.assertTrue(assess(prop(), S(block_on_unknown_event_risk=False), unknown)["approved"])
        caution = ctx(econ={"risk": "caution", "calendar_status": "ok"})
        self.assertTrue(assess(prop(), S(), caution)["approved"])
        self.assertIn("economic", failed(assess(prop(), S(block_on_caution_event_risk=True), caution)))

    def test_position_count_and_pending_approvals_count(self):
        self.assertIn("max_positions", failed(assess(prop(), S(), ctx(open_positions=[pos()] * 3))))
        pend = [{"symbol": "frxGBPUSD", "side": "buy", "decision_id": "", "notional": 100.0,
                 "risk_money": 1.0}] * 3
        self.assertIn("max_positions", failed(assess(prop(), S(), ctx(pending=pend))))

    def test_duplicates_and_hedging(self):
        same = ctx(open_positions=[pos("frxEURUSD", "buy", 0.1, 1.1, 1.095)])
        self.assertIn("duplicates", failed(assess(prop(), S(), same)))
        opp = ctx(open_positions=[pos("frxEURUSD", "sell", 0.1, 1.1, 1.105)])
        self.assertIn("duplicates", failed(assess(prop(), S(), opp)))
        self.assertTrue(assess(prop(), S(allow_hedging=True), opp)["approved"])
        self.assertIn("duplicates", failed(assess(prop(decision_id="d1"), S(),
                                                  ctx(approved_decision_ids={"d1"}))))
        pend = [{"symbol": "frxEURUSD", "side": "buy", "decision_id": "x",
                 "notional": 100.0, "risk_money": 1.0}]
        self.assertIn("duplicates", failed(assess(prop(), S(), ctx(pending=pend))))

    def test_daily_loss_counts_this_trades_risk(self):
        self.assertTrue(assess(prop(), S(), ctx(account=acct(realized_today=-150.0)))["approved"])
        r = assess(prop(), S(), ctx(account=acct(realized_today=-160.0)))
        self.assertEqual(failed(r), {"daily_loss"})
        r = assess(prop(), S(), ctx(account=acct(unrealized=-160.0)))
        self.assertEqual(failed(r), {"daily_loss"})

    def test_drawdown(self):
        r = assess(prop(), S(), ctx(account=acct(equity=10500.0, peak_equity=12000.0)))
        self.assertEqual(failed(r), {"drawdown"})
        self.assertTrue(assess(prop(), S(), ctx(account=acct(equity=11500.0, peak_equity=12000.0)))["approved"])

    def test_total_risk_assumes_unprotected_positions_risk_one_percent(self):
        one = ctx(open_positions=[pos(stop=None)])
        self.assertTrue(assess(prop(), S(), one)["approved"])
        two = ctx(open_positions=[pos(stop=None), pos(stop=None)])
        self.assertEqual(failed(assess(prop(), S(), two)), {"total_risk"})

    def test_leverage_headroom_reduces_volume_and_is_recorded(self):
        r = assess(prop(), S(), ctx(open_positions=[pos(volume=0.6, stop=1.2495)]))
        self.assertTrue(r["approved"], r["reasons"])
        self.assertEqual(r["order"]["volume"], 0.22)
        self.assertTrue(any("leverage limit" in a for a in r["adjustments"]))

    def test_no_leverage_headroom_rejects(self):
        r = assess(prop(), S(), ctx(open_positions=[pos(volume=0.8, stop=1.2495)]))
        self.assertEqual(failed(r), {"sizing", "leverage"})

    def test_tiny_risk_budget_cannot_reach_minimum_lot(self):
        r = assess(prop(), S(risk_per_trade_pct=0.05), ctx(account=acct(equity=500.0,
                                                                        start_of_day_equity=500.0,
                                                                        peak_equity=500.0,
                                                                        balance=500.0)))
        self.assertIn("sizing", failed(r))

    def test_live_proposals_are_rejected(self):
        r = assess(prop(is_paper=False), S(), ctx(account=None, account_reason="No live account."))
        self.assertTrue({"trading_mode", "account"} <= failed(r))
        r = assess(prop(is_paper=False), S(), ctx(account=None, account_reason="No live account.",
                                                  live_env_enabled=True, live_authorised=True))
        self.assertIn("account", failed(r))
        self.assertNotIn("trading_mode", failed(r))
        self.assertFalse(r["approved"])

    def test_rejection_has_no_order(self):
        r = assess(prop(), S(), ctx(emergency_stop=True))
        self.assertIsNone(r["order"])
        self.assertTrue(r["reasons"])


class DbBase(TestCase):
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

    def paper_position(self, status="open", pnl=None, closed_at=None, side="buy"):
        o = Order.objects.create(broker="paper", is_paper=True, symbol="frxEURUSD", side=side,
                                 volume=Decimal("0.10"), status="filled", origin="manual",
                                 fill_price=Decimal("1.10000"))
        return Position.objects.create(
            order=o, is_paper=True, symbol="frxEURUSD", side=side, volume=Decimal("0.10"),
            open_price=Decimal("1.10000"), origin="manual", status=status,
            realized_pnl=None if pnl is None else Decimal(str(pnl)), closed_at=closed_at)


class SettingsTests(DbBase):
    def test_owner_only_note_required_and_hard_limits(self):
        with self.assertRaises(RiskError):
            update_settings(self.analyst, {"risk_per_trade_pct": 0.25}, "x")
        with self.assertRaises(RiskError):
            update_settings(self.owner, {"risk_per_trade_pct": 0.25}, "  ")
        with self.assertRaises(RiskError):
            update_settings(self.owner, {"risk_per_trade_pct": 3.0}, "too high")
        with self.assertRaises(RiskError):
            update_settings(self.owner, {"max_total_risk_pct": 0.2}, "relation")
        with self.assertRaises(RiskError):
            update_settings(self.owner, {"nonsense": 1}, "unknown")
        with self.assertRaises(RiskError):
            update_settings(self.owner, {"max_open_positions": 2.5}, "not whole")
        self.assertEqual(RiskSettingsChange.objects.count(), 0)

    def test_successful_change_is_logged_and_used(self):
        update_settings(self.owner, {"risk_per_trade_pct": 0.25}, "be careful")
        self.assertEqual(RiskSettingsChange.objects.get().new_value, "0.25")
        self.assertTrue(AuditLog.objects.filter(action="risk_settings_changed").exists())
        v = evaluate(prop(), self.now)
        self.assertTrue(v.approved, v.reasons)
        self.assertEqual(v.volume, 0.16)


class PaperAccountTests(DbBase):
    def test_equity_peak_and_start_of_day(self):
        self.paper_position("closed", 100, self.now)
        self.paper_position("closed", -50, self.now - timedelta(hours=30))
        from .service import get_settings
        a, _ = paper_account(get_settings(), self.now, [], {})
        self.assertAlmostEqual(a["balance"], 10050.0)
        self.assertAlmostEqual(a["realized_today"], 100.0)
        self.assertAlmostEqual(a["start_of_day_equity"], 9950.0)
        self.assertAlmostEqual(a["peak_equity"], 10050.0)

    def test_open_position_marked_at_closing_price_and_stale_price_refused(self):
        from .service import get_settings
        p = [{"symbol": "frxEURUSD", "side": "buy", "volume": 0.1, "open_price": 1.1000,
              "stop_loss": None}]
        t = {"frxEURUSD": {"bid": 1.1010, "ask": 1.1011, "age": 1.0}}
        a, _ = paper_account(get_settings(), self.now, p, t)
        self.assertAlmostEqual(a["unrealized"], 10.0, places=6)
        a, reason = paper_account(get_settings(), self.now, p,
                                  {"frxEURUSD": {"bid": 1.1010, "ask": 1.1011, "age": 500.0}})
        self.assertIsNone(a)
        self.assertIn("fresh price", reason)


class VerdictTests(DbBase):
    def test_approved_verdict_is_stored_with_expiry_and_immutable(self):
        v = evaluate(prop(decision_id="d1"), self.now)
        self.assertTrue(v.approved, v.reasons)
        self.assertEqual(v.volume, 0.33)
        self.assertEqual(v.expires_at, self.now + timedelta(seconds=60))
        v.approved = False
        with self.assertRaises(RuntimeError):
            v.save()
        with self.assertRaises(RuntimeError):
            v.delete()

    def test_second_proposal_for_same_decision_is_rejected(self):
        evaluate(prop(decision_id="d1"), self.now)
        second = evaluate(prop(decision_id="d1"), self.now)
        self.assertFalse(second.approved)
        self.assertTrue(any(r.startswith("duplicates") for r in second.reasons))
        self.assertEqual(RiskVerdict.objects.count(), 2)

    def test_rejections_are_recorded_without_order_terms(self):
        ctrl = SystemControl.get()
        ctrl.emergency_stop = True
        ctrl.save()
        v = evaluate(prop(), self.now)
        self.assertFalse(v.approved)
        self.assertIsNone(v.volume)
        self.assertIsNone(v.expires_at)
        self.assertTrue(v.reasons)
        with self.assertRaises(RiskError):
            consume_approval(v.verdict_id, "x", self.now)

    def test_unknown_event_risk_blocks_by_default(self):
        EconomicEvent.objects.all().delete()
        v = evaluate(prop(), self.now)
        self.assertFalse(v.approved)
        self.assertTrue(any(r.startswith("economic") for r in v.reasons))

    def test_open_position_blocks_same_direction_and_counts_pnl(self):
        self.paper_position("open")
        v = evaluate(prop(), self.now)
        self.assertFalse(v.approved)
        self.assertTrue(any(r.startswith("duplicates") for r in v.reasons))

    def test_consume_once_before_expiry(self):
        v = evaluate(prop(decision_id="a"), self.now)
        self.assertEqual(consume_approval(v.verdict_id, "order-1", self.now).pk, v.pk)
        self.assertEqual(ApprovalUse.objects.count(), 1)
        with self.assertRaises(RiskError):
            consume_approval(v.verdict_id, "order-2", self.now)
        w = evaluate(prop(decision_id="b"), self.now)
        with self.assertRaises(RiskError):
            consume_approval(w.verdict_id, "late", self.now + timedelta(seconds=120))

    def test_emergency_stop_after_approval_blocks_use(self):
        v = evaluate(prop(decision_id="a"), self.now)
        ctrl = SystemControl.get()
        ctrl.emergency_stop = True
        ctrl.save()
        with self.assertRaises(RiskError) as cm:
            consume_approval(v.verdict_id, "x", self.now)
        self.assertIn("Emergency stop", str(cm.exception))
        self.assertEqual(ApprovalUse.objects.count(), 0)

    def test_pending_approval_blocks_a_second_one(self):
        evaluate(prop(decision_id="a"), self.now)
        v = evaluate(prop(decision_id="b"), self.now)
        self.assertFalse(v.approved)

    def test_monitor_reports_utilisation(self):
        m = monitor(self.now)
        self.assertEqual(m["mode"], "paper")
        self.assertEqual(m["account"]["equity"], 10000.0)
        self.assertTrue(all(u["value"] == 0 for u in m["utilization"]))
        evaluate(prop(decision_id="a"), self.now)
        m = monitor(self.now)
        self.assertEqual(m["pending_approvals"], 1)
        self.assertEqual(m["recent"][0]["approved"], True)

class PreviewTests(DbBase):
    def test_preview_is_stored_but_cannot_be_used_or_block_anything(self):
        pv = evaluate(prop(decision_id="d1"), self.now, purpose="preview")
        self.assertTrue(pv.approved, pv.reasons)
        self.assertEqual(pv.purpose, "preview")
        self.assertIsNone(pv.expires_at)
        with self.assertRaises(RiskError):
            consume_approval(pv.verdict_id, "x", self.now)
        gate = evaluate(prop(decision_id="d1"), self.now)
        self.assertTrue(gate.approved, gate.reasons)
        self.assertEqual(gate.purpose, "gate")
        self.assertEqual(monitor(self.now)["pending_approvals"], 1)

    def test_unknown_purpose_is_refused(self):
        with self.assertRaises(RiskError):
            evaluate(prop(), self.now, purpose="whatever")