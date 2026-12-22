from django.test import TestCase

# Create your tests here.
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from accounts.models import User
from brokers.models import Order, Position
from central_ai.brain import run_cycle
from central_ai.models import AIState, Decision, EngineEvent, StateTransition
from central_ai.state import PENDING_STATES, StateError, set_state
from execution.models import ExecutionEvent, TradeRequest
from market_data.models import Candle
from risk.models import RiskVerdict

from .counterfactual import has_gap, simulate
from .findings import build_findings
from .learning import maybe_learn
from .models import CounterfactualResult, PerformanceSnapshot
from .outcomes import closed_trades
from .rejected import classify, evaluate_counterfactuals, ready_queryset
from .service import learning_due, refresh
from .stats import (execution_quality, group, max_drawdown, mean_ci, summarize,
                    summarize_cf)


def t(pnl, r=None, **kw):
    d = {"pnl": pnl, "r": r, "source": "brain", "slippage_pips": None, "spread_cost": None,
         "duration_min": 10.0, "exit_reason": "take_profit" if pnl > 0 else "stop_loss",
         "strategy": "day_trading", "regime": "trending_up", "timeframe": "M15",
         "origin": "sintra_automated", "closed_at": 0}
    d.update(kw)
    return d


class StatsTests(SimpleTestCase):
    def test_summary_known_values(self):
        rows = [t(10.0, 1.0), t(-5.0, -0.5), t(10.0, 1.0), t(-5.0, -0.5)]
        s = summarize(rows)
        self.assertEqual((s["trades"], s["wins"], s["win_rate"]), (4, 2, 0.5))
        self.assertEqual((s["net_pnl"], s["expectancy_usd"], s["profit_factor"]), (10.0, 2.5, 2.0))
        self.assertEqual((s["avg_win"], s["avg_loss"], s["max_drawdown_usd"]), (10.0, 5.0, 5.0))
        self.assertEqual(s["expectancy_r"], 0.25)
        self.assertEqual((s["verdict"], s["enough_evidence"]), ("too_few_trades", False))
        self.assertEqual(summarize([])["verdict"], "too_few_trades")

    def test_mean_ci_and_drawdown(self):
        self.assertIsNone(mean_ci([1.0]))
        self.assertEqual(max_drawdown([5, -3, -4, 10]), 7)
        self.assertEqual(max_drawdown([-5, 1]), 5)
        m, lo, hi = mean_ci([2.0, 2.0, 2.0])
        self.assertEqual((m, lo, hi), (2.0, 2.0, 2.0))

    def test_verdicts(self):
        pos = summarize([t(10.0)] * 30 + [t(-2.0)] * 10)
        self.assertEqual((pos["verdict"], pos["edge"]["unit"]), ("positive_edge", "USD"))
        pos_r = summarize([t(10.0, 1.0)] * 30 + [t(-2.0, -0.2)] * 10)
        self.assertEqual((pos_r["verdict"], pos_r["edge"]["unit"]), ("positive_edge", "R"))
        neg = summarize([t(-10.0)] * 30 + [t(2.0)] * 10)
        self.assertEqual(neg["verdict"], "negative_edge")
        flat = summarize([t(10.0), t(-10.0)] * 20)
        self.assertEqual(flat["verdict"], "inconclusive")

    def test_group_keeps_order_and_separates(self):
        g = group([t(5.0, strategy="a"), t(-1.0, strategy="b"), t(2.0, strategy="a")],
                  lambda r: r["strategy"])
        self.assertEqual(list(g), ["a", "b"])
        self.assertEqual((g["a"]["trades"], g["a"]["net_pnl"], g["b"]["net_pnl"]), (2, 7.0, -1.0))

    def test_execution_quality(self):
        rows = [t(5.0, slippage_pips=0.2, spread_cost=1.0),
                t(-5.0, slippage_pips=-0.1, spread_cost=2.0),
                t(-5.0, slippage_pips=0.5, spread_cost=3.0),
                t(1.0, source="manual", slippage_pips=9.0)]
        q = execution_quality(rows)
        self.assertEqual((q["brain_trades"], q["slippage_trades"]), (3, 3))
        self.assertEqual((q["mean_slippage_pips"], q["max_slippage_pips"]), (0.2, 0.5))
        self.assertAlmostEqual(q["adverse_share"], 0.6667, places=4)
        self.assertEqual((q["total_spread_cost"], q["mean_spread_cost"]), (6.0, 2.0))
        self.assertAlmostEqual(q["stop_share"], 0.6667, places=4)
        self.assertEqual(execution_quality([])["brain_trades"], 0)

    def test_counterfactual_summary(self):
        rows = ([{"outcome": "target", "r": 2.0}] * 14 + [{"outcome": "stop", "r": -1.0}] * 26)
        s = summarize_cf(rows)
        self.assertEqual((s["resolved"], s["mean_r"], s["target_share"]), (40, 0.05, 0.35))
        self.assertEqual(s["verdict"], "inconclusive")
        loss = summarize_cf([{"outcome": "stop", "r": -1.0}] * 40)
        self.assertEqual(loss["verdict"], "hypothetical_loss")
        self.assertEqual(summarize_cf(rows[:5])["verdict"], "too_few")
        self.assertEqual(summarize_cf([])["verdict"], "too_few")


def c(high, low, close, i=0):
    return {"open_time": 1000 + 900 * i, "high": high, "low": low, "close": close}


class SimulationTests(SimpleTestCase):
    def test_buy_target_stop_and_ambiguity(self):
        flat = c(1.1010, 1.0995, 1.1005)
        r = simulate("buy", 1.1000, 0.001, [flat, c(1.1031, 1.1000, 1.1020)], 1.5, 2.0, 2)
        self.assertEqual((r["outcome"], r["r"], r["candles"]), ("target", 2.0, 2))
        r = simulate("buy", 1.1000, 0.001, [c(1.1005, 1.0984, 1.0990)], 1.5, 2.0, 1)
        self.assertEqual((r["outcome"], r["r"], r["ambiguous"]), ("stop", -1.0, False))
        r = simulate("buy", 1.1000, 0.001, [c(1.1040, 1.0984, 1.1000)], 1.5, 2.0, 1)
        self.assertEqual((r["outcome"], r["ambiguous"]), ("stop", True))

    def test_sell_and_timeout(self):
        r = simulate("sell", 1.1000, 0.001, [c(1.1016, 1.0995, 1.1010)], 1.5, 2.0, 1)
        self.assertEqual(r["outcome"], "stop")
        r = simulate("sell", 1.1000, 0.001, [c(1.1005, 1.0969, 1.0980)], 1.5, 2.0, 1)
        self.assertEqual((r["outcome"], r["r"]), ("target", 2.0))
        r = simulate("buy", 1.1000, 0.001, [c(1.1005, 1.0995, 1.1006)] * 3, 1.5, 2.0, 3)
        self.assertEqual((r["outcome"], r["candles"]), ("timeout", 3))
        self.assertAlmostEqual(r["r"], 0.4, places=6)

    def test_gap_detection(self):
        ok = [{"open_time": 1900}, {"open_time": 2800}, {"open_time": 3700}]
        self.assertFalse(has_gap(1000, ok, 900))
        bad = [{"open_time": 1900}, {"open_time": 2800}, {"open_time": 6400}]
        self.assertTrue(has_gap(1000, bad, 900))


class ClassifyTests(SimpleTestCase):
    def d(self, action, direction=""):
        return SimpleNamespace(action=action, direction=direction)

    def r(self, status):
        return SimpleNamespace(status=status)

    def test_categories(self):
        self.assertEqual(classify(self.d("BUY"), None), ("not_sent", "buy"))
        self.assertEqual(classify(self.d("SELL"), self.r("risk_rejected")), ("risk_rejected", "sell"))
        for status, cat in {"rejected_by_owner": "owner_rejected", "expired": "owner_expired",
                            "rate_limited": "rate_limited", "cancelled": "cancelled",
                            "failed": "execution_failed"}.items():
            self.assertEqual(classify(self.d("BUY"), self.r(status))[0], cat)
        self.assertEqual(classify(self.d("BUY"), self.r("executed")), (None, None))
        self.assertEqual(classify(self.d("HOLD", "bullish"), None), ("held", "buy"))
        self.assertEqual(classify(self.d("HOLD", "bearish"), None), ("held", "sell"))
        self.assertEqual(classify(self.d("HOLD", ""), None), (None, None))


class Fixtures(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.base = (int(self.now.timestamp()) // 900) * 900 - 100 * 900
        self.owner = User.objects.create_user("own", password="x", role="owner")
        self._k = 0

    def decision(self, n, action="BUY", direction="bullish", atr=0.001, base=None,
                 spread=0.0001, bid=1.1000, ask=1.1001, analysis=True):
        self._k += 1
        ev = ({"analysis": {"available": True, "close": 1.1000, "indicators": {"atr_14": atr}}}
              if analysis else {"analysis": {"available": False}})
        return Decision.objects.create(
            decision_id=n * 32, symbol="frxEURUSD", timeframe="M15",
            base_time=(self.base - self._k) if base is None else base,
            bid=bid, ask=ask, spread=spread, action=action, direction=direction,
            strategy="day_trading", regime="trending_up", explanation="e",
            reasons=["r"], evidence=ev)

    def candles(self, specs, start=None):
        start = self.base if start is None else start
        Candle.objects.bulk_create([
            Candle(symbol="frxEURUSD", timeframe="M15", open_time=start + 900 * (i + 1),
                   open=close, high=h, low=l, close=close, source="t")
            for i, (h, l, close) in enumerate(specs)])

    def flat(self, n=24, first=None):
        specs = [(1.1005, 1.0995, 1.1000)] * n
        if first:
            specs[0] = first
        return specs

    def make_position(self, n, pnl="-25.00", with_request=True):
        order = Order.objects.create(
            broker="paper", is_paper=True, symbol="frxEURUSD", side="buy",
            volume=Decimal("0.33"), status="filled", fill_price=Decimal("1.1001"),
            origin="sintra_automated" if with_request else "manual")
        pos = Position.objects.create(
            order=order, is_paper=True, symbol="frxEURUSD", side="buy",
            volume=Decimal("0.33"), open_price=Decimal("1.1001"),
            stop_loss=Decimal("1.0986"), take_profit=Decimal("1.1031"),
            origin=order.origin, status="closed", close_price=Decimal("1.0986"),
            realized_pnl=Decimal(pnl), closed_at=self.now)
        if with_request:
            dec = self.decision(chr(96 + n))
            vid = f"{n:032d}"
            RiskVerdict.objects.create(
                verdict_id=vid, symbol="frxEURUSD", side="buy", timeframe="M15",
                origin="sintra_automated", approved=True, purpose="gate", volume=0.33,
                risk_money=50.0, entry_reference=1.1001, reasons=[], checks=[],
                adjustments=[], details={})
            TradeRequest.objects.create(
                decision_id=dec.decision_id, symbol="frxEURUSD", side="buy",
                timeframe="M15", mode="auto_paper", status="executed", position=pos,
                verdict_id=vid)
            ExecutionEvent.objects.create(kind="executed", position_id=pos.pk,
                                          decision_id=dec.decision_id,
                                          data={"slippage_pips": 0.3})
            ExecutionEvent.objects.create(kind="closed", position_id=pos.pk,
                                          decision_id=dec.decision_id,
                                          data={"reason": "stop_loss"})
        return pos


class OutcomeTests(Fixtures):
    def test_trades_are_linked_to_decision_risk_and_events(self):
        self.make_position(1)
        self.make_position(2, pnl="10.00", with_request=False)
        rows = closed_trades()
        brain, manual = rows[0], rows[1]
        self.assertEqual((brain["source"], brain["strategy"], brain["regime"],
                          brain["timeframe"]), ("brain", "day_trading", "trending_up", "M15"))
        self.assertEqual((brain["pnl"], brain["r"], brain["slippage_pips"],
                          brain["exit_reason"]), (-25.0, -0.5, 0.3, "stop_loss"))
        self.assertAlmostEqual(brain["spread_cost"], 3.3, places=6)
        self.assertGreaterEqual(brain["duration_min"], 0)
        self.assertEqual((manual["source"], manual["strategy"], manual["r"],
                          manual["exit_reason"]), ("manual", "manual", None, "manual_close"))
        self.assertIsNone(manual["slippage_pips"])

    def test_open_positions_are_not_counted(self):
        self.make_position(1)
        Position.objects.update(status="open", realized_pnl=None, closed_at=None)
        self.assertEqual(closed_trades(), [])


class CounterfactualDbTests(Fixtures):
    def test_resolution_and_categories(self):
        a = self.decision("a", "BUY")
        b = self.decision("b", "HOLD", direction="bearish")
        self.decision("c", "HOLD", direction="")
        self.decision("d", "NO_TRADE", direction="bullish")
        e = self.decision("e", "BUY")
        f = self.decision("f", "SELL")
        for dec, side, status in ((e, "buy", "executed"), (f, "sell", "risk_rejected")):
            TradeRequest.objects.create(decision_id=dec.decision_id, symbol="frxEURUSD",
                                        side=side, timeframe="M15", mode="approval",
                                        status=status)
        self.candles(self.flat(first=(1.1040, 1.0995, 1.1020)))
        out = evaluate_counterfactuals(self.now)
        self.assertEqual((out["resolved"], out["void"], out["waiting"]), (3, 0, 0))
        res = {r.decision.decision_id[0]: r for r in CounterfactualResult.objects.all()}
        self.assertEqual(set(res), {"a", "b", "f"})
        self.assertEqual((res["a"].category, res["a"].outcome, res["a"].r), ("not_sent", "target", 2.0))
        self.assertEqual((res["a"].entry, res["a"].entry_source, res["a"].candles_to_exit),
                         (1.1001, "quote", 1))
        self.assertEqual((res["b"].category, res["b"].side, res["b"].outcome, res["b"].r),
                         ("held", "sell", "stop", -1.0))
        self.assertEqual((res["f"].category, res["f"].outcome), ("risk_rejected", "stop"))
        again = evaluate_counterfactuals(self.now)
        self.assertEqual((again["resolved"], again["void"]), (0, 0))
        self.assertEqual(CounterfactualResult.objects.count(), 3)

    def test_results_are_immutable(self):
        self.decision("a")
        self.candles(self.flat())
        evaluate_counterfactuals(self.now)
        r = CounterfactualResult.objects.get()
        r.r = 99.0
        with self.assertRaises(RuntimeError):
            r.save()
        with self.assertRaises(RuntimeError):
            r.delete()

    def test_recent_decisions_are_not_ready(self):
        recent = (int(self.now.timestamp()) // 900) * 900 - 2 * 900
        self.decision("a", base=recent)
        self.assertEqual(ready_queryset(self.now.timestamp()).count(), 0)
        out = evaluate_counterfactuals(self.now)
        self.assertEqual((out["resolved"], out["void"], out["waiting"]), (0, 0, 0))

    def test_waiting_then_void_when_candles_never_arrive(self):
        base = (int(self.now.timestamp()) // 900) * 900 - 25 * 900
        self.decision("a", base=base)
        self.candles(self.flat(5), start=base)
        out = evaluate_counterfactuals(self.now)
        self.assertEqual((out["waiting"], out["resolved"], out["void"]), (1, 0, 0))
        self.assertEqual(CounterfactualResult.objects.count(), 0)
        out = evaluate_counterfactuals(self.now + timedelta(hours=1))
        self.assertEqual(out["void"], 1)
        self.assertIn("Not enough later candles", CounterfactualResult.objects.get().reason)

    def test_missing_atr_is_void(self):
        self.decision("a", analysis=False)
        out = evaluate_counterfactuals(self.now)
        self.assertEqual(out["void"], 1)
        self.assertTrue(CounterfactualResult.objects.get().reason.startswith("No ATR"))

    def test_gap_after_the_decision_is_void(self):
        d = self.decision("a")
        Candle.objects.bulk_create([
            Candle(symbol="frxEURUSD", timeframe="M15",
                   open_time=d.base_time + 900 * (i + 1) + (4500 if i >= 12 else 0),
                   open=1.1, high=1.1005, low=1.0995, close=1.1, source="t")
            for i in range(24)])
        out = evaluate_counterfactuals(self.now)
        self.assertEqual(out["void"], 1)
        self.assertIn("gap", CounterfactualResult.objects.get().reason.lower())


class FindingsTests(SimpleTestCase):
    def test_findings(self):
        trades = {"overall": {"trades": 40}, "by_strategy": {"day_trading": {
            "trades": 40, "verdict": "negative_edge",
            "edge": {"unit": "R", "mean": -0.3, "ci": [-0.5, -0.1]}}}}
        execq = {"brain_trades": 40, "slippage_trades": 40, "mean_slippage_pips": 0.8,
                 "stop_share": 0.8}
        cf = {"by_category": {"not_sent": {"resolved": 40, "mean_r": 0.2,
                                           "mean_r_ci": [0.05, 0.35]}}}
        dm = [{"model": "m v1", "evaluated": 300, "walk_forward_accuracy": 0.55,
               "overall": {"accuracy": 0.45, "ci": [0.40, 0.51],
                           "baseline_accuracy": 0.48, "baseline_ci": [0.43, 0.54]}}]
        vm = [{"model": "v v1", "evaluated": 300,
               "overall": {"coverage": 0.60, "coverage_ci": [0.54, 0.65], "skill": -0.05}}]
        f = build_findings(trades, execq, cf, dm, vm)
        kinds = [(x["severity"], x["kind"], x["subject"]) for x in f]
        self.assertIn(("warning", "strategy", "day_trading"), kinds)
        self.assertIn(("warning", "execution", "slippage"), kinds)
        self.assertIn(("warning", "execution", "exits"), kinds)
        self.assertIn(("info", "rejected", "not_sent"), kinds)
        self.assertEqual(len([x for x in f if x["subject"] == "m v1"]), 1)
        self.assertEqual(len([x for x in f if x["subject"] == "v v1"]), 2)
        none = build_findings({"overall": {"trades": 0}, "by_strategy": {}}, {},
                              {"by_category": {}}, [], [])
        self.assertEqual(none[0]["kind"], "evidence")


class LearningTests(Fixtures):
    def test_not_due_with_nothing_to_learn_from(self):
        self.assertEqual(learning_due(self.now), (False, ""))

    def test_snapshot_then_quiet_then_due_again(self):
        self.make_position(1)
        self.assertTrue(learning_due(self.now)[0])
        snap = refresh(self.now)
        self.assertEqual(snap.report["evidence"]["closed_trades"], 1)
        self.assertEqual(snap.report["trades"]["overall"]["trades"], 1)
        self.assertEqual(learning_due(self.now + timedelta(minutes=30)), (False, ""))
        self.make_position(2)
        self.assertFalse(learning_due(self.now + timedelta(minutes=1))[0])
        self.assertTrue(learning_due(self.now + timedelta(minutes=30))[0])

    def test_refresh_resolves_pending_hypotheticals(self):
        self.decision("a")
        self.candles(self.flat())
        snap = refresh(self.now)
        self.assertEqual(snap.report["evidence"]["counterfactual_resolved"], 1)
        self.assertEqual(snap.report["counterfactual"]["by_category"]["not_sent"]["resolved"], 1)

    def test_learning_state_is_reachable_and_exits_only_to_monitoring_or_idle(self):
        self.assertEqual(PENDING_STATES, [])
        set_state("CONNECTING")
        set_state("IDLE", "x")
        set_state("LEARNING_FROM_RESULTS")
        with self.assertRaises(StateError):
            set_state("EXECUTING")
        set_state("IDLE")
        self.assertEqual(AIState.get().state, "IDLE")

    def test_cycle_learns_when_new_results_exist(self):
        AIState.get()
        AIState.objects.filter(pk=1).update(state="MONITORING")
        self.make_position(1)
        data = {"results": [], "market": {"closed": False, "open_sessions": []},
                "economic_risk": "clear", "alignment": {"label": "no_data"},
                "spread_used": None}
        run_cycle("frxEURUSD", self.now, scan_fn=lambda s, n: data)
        states = list(StateTransition.objects.values_list("to_state", flat=True))
        self.assertEqual(states[:3], ["LEARNING_FROM_RESULTS", "MONITORING", "SCANNING"])
        self.assertTrue(EngineEvent.objects.filter(engine="performance", ok=True).exists())
        self.assertEqual(PerformanceSnapshot.objects.count(), 1)

    def test_failed_learning_restores_state_and_logs_failure(self):
        self.make_position(1)
        AIState.get()
        AIState.objects.filter(pk=1).update(state="MONITORING")
        with patch("performance.learning.refresh", side_effect=RuntimeError("boom")):
            maybe_learn("MONITORING", self.now)
        self.assertEqual(AIState.get().state, "MONITORING")
        e = EngineEvent.objects.get(engine="performance")
        self.assertFalse(e.ok)
        self.assertIn("boom", e.detail)


class ApiTests(Fixtures):
    def test_login_required(self):
        self.assertIn(self.client.get("/api/performance/report/").status_code, (401, 403))
        self.assertEqual(self.client.get("/performance/").status_code, 302)

    def test_no_snapshot_then_report(self):
        self.client.force_login(self.owner)
        d = self.client.get("/api/performance/report/").json()
        self.assertFalse(d["available"])
        refresh(self.now)
        d = self.client.get("/api/performance/report/").json()
        self.assertTrue(d["available"])
        self.assertEqual(d["report"]["trades"]["overall"]["trades"], 0)
        self.assertTrue(any(f["kind"] == "evidence" for f in d["report"]["findings"]))
        self.assertEqual(self.client.get("/performance/").status_code, 200)