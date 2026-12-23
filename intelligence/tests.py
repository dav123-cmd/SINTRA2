from django.test import TestCase

# Create your tests here.
import numpy as np
import pandas as pd
from django.test import SimpleTestCase

from .liquidity import equal_levels
from .levels import breakout, fibonacci, sr_zones, swing_points
from .patterns import detect_patterns

from .structure import analyse_structure, consolidation, walk
from . import indicators as ind


def frame(close, spread=0.0005):
    close = pd.Series(close, dtype=float)
    return pd.DataFrame({"open": close, "high": close + spread,
                         "low": close - spread, "close": close})


class IndicatorTests(SimpleTestCase):
    def test_sma_known_values(self):
        out = ind.sma(pd.Series([1.0, 2, 3, 4, 5]), 3)
        self.assertTrue(np.isnan(out.iloc[1]))
        self.assertEqual(list(out.iloc[2:]), [2.0, 3.0, 4.0])

    def test_ema_of_constant_series_is_constant(self):
        out = ind.ema(pd.Series([1.1] * 50), 10)
        self.assertAlmostEqual(out.iloc[-1], 1.1)

    def test_rsi_all_gains_is_100(self):
        out = ind.rsi(pd.Series(np.arange(1, 60, dtype=float)))
        self.assertEqual(out.iloc[-1], 100.0)

    def test_rsi_bounds(self):
        rng = np.random.default_rng(1)
        close = pd.Series(1.1 + np.cumsum(rng.normal(0, 0.001, 300)))
        out = ind.rsi(close).dropna()
        self.assertTrue(((out >= 0) & (out <= 100)).all())

    def test_bollinger_ordering(self):
        rng = np.random.default_rng(2)
        close = pd.Series(1.1 + np.cumsum(rng.normal(0, 0.001, 200)))
        bb = ind.bollinger(close).dropna()
        self.assertTrue((bb["upper"] >= bb["mid"]).all())
        self.assertTrue((bb["mid"] >= bb["lower"]).all())

    def test_atr_constant_range(self):
        df = frame([1.1] * 60, spread=0.001)
        self.assertAlmostEqual(ind.atr(df).iloc[-1], 0.002)

    def test_adx_strong_uptrend(self):
        df = frame(1.0 + np.arange(120) * 0.001)
        out = ind.adx(df)
        self.assertGreater(out["adx"].iloc[-1], 90)
        self.assertGreater(out["plus_di"].iloc[-1], out["minus_di"].iloc[-1])

    def test_stochastic_bounds(self):
        rng = np.random.default_rng(3)
        df = frame(1.1 + np.cumsum(rng.normal(0, 0.001, 300)))
        k = ind.stochastic(df)["k"].dropna()
        self.assertTrue(((k >= 0) & (k <= 100)).all())

    def test_macd_histogram_identity(self):
        rng = np.random.default_rng(4)
        close = pd.Series(1.1 + np.cumsum(rng.normal(0, 0.001, 200)))
        m = ind.macd(close).dropna()
        self.assertTrue(np.allclose(m["hist"], m["macd"] - m["signal"]))




def ohlc(rows):
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"])
    df["open_time"] = np.arange(len(df)) * 900 + 1_700_000_000
    return df


class StructureTests(SimpleTestCase):
    def test_swings_and_no_lookahead(self):
        zig = [1, 2, 3, 4, 3, 2, 1, 2, 3, 4, 3, 2, 1, 2, 3]
        df = ohlc([(x, x + 0.1, x - 0.1, x) for x in zig])
        sw = swing_points(df, n=3)
        self.assertEqual([s["i"] for s in sw if s["type"] == "high"], [3, 9])
        self.assertEqual([s["i"] for s in sw if s["type"] == "low"], [6])
        self.assertNotIn(12, [s["i"] for s in sw])  # unconfirmed, must be absent

    def test_sr_zone_clustering(self):
        sw = [{"time": 1, "price": p, "type": "low"} for p in (1.10, 1.1002, 1.1001, 1.20)]
        zones = sr_zones(sw, 0.001, 1.15)
        self.assertEqual(len(zones), 1)
        self.assertEqual(zones[0]["touches"], 3)
        self.assertEqual(zones[0]["kind"], "support")

    def test_fibonacci_up_and_down(self):
        up = [{"i": 1, "time": 1, "price": 1.0, "type": "low"},
              {"i": 5, "time": 5, "price": 2.0, "type": "high"}]
        self.assertAlmostEqual(fibonacci(up)["levels"]["0.5"], 1.5)
        self.assertAlmostEqual(fibonacci(up)["levels"]["0.618"], 1.382)
        down = [{"i": 1, "time": 1, "price": 2.0, "type": "high"},
                {"i": 5, "time": 5, "price": 1.0, "type": "low"}]
        self.assertEqual(fibonacci(down)["direction"], "down")
        self.assertAlmostEqual(fibonacci(down)["levels"]["0.5"], 1.5)
        self.assertIsNone(fibonacci(up[:1]))

    def test_bullish_engulfing(self):
        rows = [(1.1005, 1.1010, 1.1000, 1.1005)] * 8
        rows.append((1.1010, 1.1012, 1.0998, 1.1000))
        rows.append((1.0998, 1.1014, 1.0996, 1.1012))
        names = [p["pattern"] for p in detect_patterns(ohlc(rows), lookback=1)]
        self.assertIn("bullish_engulfing", names)

    def test_doji(self):
        rows = [(1.1005, 1.1010, 1.1000, 1.1005)] * 8
        rows.append((1.1000, 1.1010, 1.0990, 1.10001))
        names = [p["pattern"] for p in detect_patterns(ohlc(rows), lookback=1)]
        self.assertIn("doji", names)

    def test_breakout_up_and_none(self):
        rows = [(1.100, 1.101, 1.099, 1.100)] * 24
        self.assertIsNone(breakout(ohlc(rows))["direction"])
        rows.append((1.100, 1.106, 1.100, 1.105))
        res = breakout(ohlc(rows))
        self.assertEqual(res["direction"], "up")
        self.assertAlmostEqual(res["level"], 1.101)

    

ZIG = [10, 11, 12, 13, 12, 11, 10.5, 11.5, 12.5, 13.5, 15, 14, 13, 12,
       11.8, 12.8, 14, 15.5, 17, 16, 15, 14, 13, 12, 11]


def zig_df(values):
    return ohlc([(x, x + 0.1, x - 0.1, x) for x in values])


def key(e):
    return (e["type"], e["direction"], e["time"], e["level"])


class MarketStructureTests(SimpleTestCase):
    def test_events_in_uptrend_then_reversal(self):
        labelled, events, trend = walk(zig_df(ZIG))
        self.assertEqual([(e["type"], e["direction"]) for e in events],
                         [("bos", "up"), ("bos", "up"), ("choch", "down")])
        self.assertEqual(trend, "down")
        labels = [s["label"] for s in labelled]
        self.assertIn("HH", labels)
        self.assertIn("HL", labels)

    def test_no_lookahead(self):
        full = walk(zig_df(ZIG))[1]
        prefix = walk(zig_df(ZIG).iloc[:18])[1]
        self.assertEqual([key(e) for e in prefix], [key(e) for e in full[:2]])

    def test_state_is_transition_right_after_choch(self):
        res = analyse_structure(zig_df(ZIG))
        self.assertEqual(res["state"], "transition_to_down")
        self.assertEqual(res["events"][-1]["candles_ago"], 0)

    def test_consolidation_flag(self):
        flat = ohlc([(1.1, 1.101, 1.099, 1.1)] * 25)
        self.assertTrue(consolidation(flat, 0.001, 15)["active"])
        self.assertFalse(consolidation(flat, 0.001, 40)["active"])
        self.assertIsNone(consolidation(flat, None, 15)["active"])
        ramp = ohlc([(1 + i * .01, 1.001 + i * .01, .999 + i * .01, 1 + i * .01) for i in range(25)])
        self.assertFalse(consolidation(ramp, 0.002, 15)["active"])

from .liquidity import (detect_sweeps, displacements, equal_levels,
                        fair_value_gaps, order_blocks)


class LiquidityTests(SimpleTestCase):
    def test_equal_highs_detected_and_swept_flag(self):
        sw = [{"i": 2, "time": 1, "price": 1.1000, "type": "high"},
              {"i": 8, "time": 2, "price": 1.10005, "type": "high"}]
        rows = [(1.09, 1.095, 1.085, 1.09)] * 12
        res = equal_levels(sw, 0.0002, ohlc(rows))
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["type"], "equal_highs")
        self.assertFalse(res[0]["swept"])
        rows[10] = (1.09, 1.103, 1.085, 1.09)
        self.assertTrue(equal_levels(sw, 0.0002, ohlc(rows))[0]["swept"])

    def test_sweep_requires_close_back_inside(self):
        sw = [{"i": 2, "time": 1, "price": 1.10, "type": "high"}]
        base = [(1.09, 1.095, 1.085, 1.09)] * 10
        base[8] = (1.095, 1.102, 1.09, 1.099)
        res = detect_sweeps(ohlc(base), sw, n=3, lookback=10)
        self.assertEqual([(s["side"], s["level"]) for s in res], [("buy_side", 1.10)])
        base[8] = (1.095, 1.102, 1.09, 1.101)  # closes above: a breakout, not a sweep
        self.assertEqual(detect_sweeps(ohlc(base), sw, n=3, lookback=10), [])

    def test_sweep_ignores_unconfirmed_swing(self):
        sw = [{"i": 6, "time": 1, "price": 1.10, "type": "high"}]  # confirmed at 9
        base = [(1.09, 1.095, 1.085, 1.09)] * 10
        base[8] = (1.095, 1.102, 1.09, 1.099)
        self.assertEqual(detect_sweeps(ohlc(base), sw, n=3, lookback=10), [])

    def test_fair_value_gap_statuses(self):
        rows = [(1.098, 1.100, 1.097, 1.099), (1.099, 1.106, 1.099, 1.105),
                (1.105, 1.108, 1.103, 1.107), (1.107, 1.109, 1.1045, 1.108)]
        res = fair_value_gaps(ohlc(rows), 0.001)
        self.assertEqual((res[0]["kind"], res[0]["status"], res[0]["low"], res[0]["high"]),
                         ("bullish", "open", 1.100, 1.103))
        rows[3] = (1.107, 1.109, 1.1015, 1.108)
        self.assertEqual(fair_value_gaps(ohlc(rows), 0.001)[0]["status"], "partially_filled")
        rows[3] = (1.107, 1.109, 1.0995, 1.108)
        self.assertEqual(fair_value_gaps(ohlc(rows), 0.001), [])

    def test_order_block_and_mitigation(self):
        flat = (1.1000, 1.1004, 1.0996, 1.1000)
        rows = [flat] * 6 + [(1.1005, 1.1008, 1.0995, 1.0998),
                             (1.0998, 1.1032, 1.0996, 1.1030),
                             (1.1030, 1.1040, 1.1020, 1.1035)]
        df = ohlc(rows)
        atr = pd.Series([0.001] * len(df))
        disp = displacements(df, atr)
        self.assertEqual([d["direction"] for d in disp], ["up"])
        obs = order_blocks(df, disp)
        self.assertEqual((obs[0]["kind"], obs[0]["low"], obs[0]["high"]),
                         ("bullish", 1.0995, 1.1008))
        rows.append((1.1035, 1.1036, 1.1000, 1.1010))  # trades back into the block
        df2 = ohlc(rows)
        after = order_blocks(df2, displacements(df2, pd.Series([0.001] * len(df2))))
        self.assertNotIn("bullish", [o["kind"] for o in after])  # the big down candle makes a new bearish one

from .mtf import TF_ORDER, combine


def tfs(**biases):
    out = {}
    for t in ["M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1"]:
        b = biases.get(t, "unavailable")
        out[t] = ({"available": False, "reason": "x"} if b == "unavailable" else
                  {"available": True, "bias": b, "score": 0, "adx": 30,
                   "trend_strength": "trending", "structure": "x",
                   "atr": 0.001, "close": 1.1})
    return out


class MultiTimeframeTests(SimpleTestCase):
    def test_all_bullish_is_aligned(self):
        data = tfs(**{t: "bullish" for t in
                      ["M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1"]})
        a = combine(data)["alignment"]
        self.assertEqual((a["label"], a["score"]), ("aligned_bullish", 1.0))

    def test_conflicting_and_group_conflict(self):
        data = tfs(M1="bearish", M5="bearish", M15="bearish",
                   H1="bullish", H4="bullish", D1="bullish", W1="bullish")
        res = combine(data)
        self.assertEqual(res["alignment"]["label"], "conflicting")
        self.assertTrue(any("higher" in c and "lower" in c for c in res["conflicts"]))

    def test_unavailable_excluded_from_counts(self):
        res = combine(tfs(H1="bullish", H4="bullish"))
        self.assertEqual(res["alignment"]["available"], 2)
        self.assertEqual(res["alignment"]["label"], "aligned_bullish")
        self.assertEqual(res["suitability"]["W1"]["rating"], "unavailable")

    def test_no_data(self):
        self.assertEqual(combine(tfs())["alignment"]["label"], "no_data")

    def test_suitability_from_spread(self):
        res = combine(tfs(M1="neutral", H1="neutral"), spread=0.0002)
        self.assertEqual(res["suitability"]["M1"]["rating"], "acceptable")
        self.assertEqual(res["suitability"]["M1"]["cost_ratio"], 0.2)
        none = combine(tfs(M1="neutral"), spread=None)
        self.assertEqual(none["suitability"]["M1"]["rating"], "unknown")

from datetime import datetime, timedelta, timezone as tz

from .economic import assess, currencies_for

NOW = datetime(2026, 12, 23, 13, 0, tzinfo=tz.utc)
FAR = NOW + timedelta(days=3)


def ev(minutes, impact="high", title="Event"):
    return {"title": title, "currency": "USD", "impact": impact,
            "scheduled_at": NOW + timedelta(minutes=minutes)}


class EconomicTests(SimpleTestCase):
    def test_currencies(self):
        self.assertEqual(currencies_for("frxEURUSD"), ["EUR", "USD"])
        self.assertEqual(currencies_for("garbage"), [])

    def test_high_impact_window_edges(self):
        self.assertEqual(assess([ev(20)], NOW, FAR)["risk"], "blocked")
        self.assertEqual(assess([ev(31)], NOW, FAR)["risk"], "clear")
        self.assertEqual(assess([ev(-10)], NOW, FAR)["risk"], "blocked")
        self.assertEqual(assess([ev(-16)], NOW, FAR)["risk"], "clear")
        self.assertEqual(assess([ev(20)], NOW, FAR)["active"][0]["phase"], "before")

    def test_medium_is_caution_and_low_is_ignored(self):
        self.assertEqual(assess([ev(10, "medium")], NOW, FAR)["risk"], "caution")
        self.assertEqual(assess([ev(10, "low")], NOW, FAR)["risk"], "clear")

    def test_no_coverage_is_unknown_not_clear(self):
        self.assertEqual(assess([], NOW, None)["risk"], "unknown")
        self.assertEqual(assess([], NOW, None)["calendar_status"], "no_data")
        stale = assess([], NOW, NOW + timedelta(hours=2))
        self.assertEqual((stale["risk"], stale["calendar_status"]), ("unknown", "stale"))
        self.assertEqual(assess([], NOW, FAR)["risk"], "clear")

    def test_active_event_blocks_even_without_coverage(self):
        self.assertEqual(assess([ev(5)], NOW, None)["risk"], "blocked")

    def test_next_high_and_upcoming_order(self):
        res = assess([ev(300), ev(120, "medium"), ev(200)], NOW, FAR)
        self.assertEqual(res["next_high"]["scheduled_at"],
                         (NOW + timedelta(minutes=200)).isoformat())
        self.assertEqual(len(res["upcoming"]), 3)

from .mtf import TF_ORDER
from .scanner import (evaluate, market_sessions, quality_of, regime_of,
                      volatility_label)


def mk(bias="bullish", structure="trending_up", adx=30.0):
    return {"available": True, "bias": bias, "score": 2, "adx": adx,
            "structure": structure, "atr": 0.001, "close": 1.1,
            "trend_strength": "trending"}


GOOD = {t: {"rating": "good", "cost_ratio": 0.05} for t in TF_ORDER}


def run(per=None, suit=GOOD, vol="normal", age=100, econ="clear", closed=False, tf="M15"):
    per = per or {t: mk() for t in TF_ORDER}
    return evaluate(tf, per, suit, vol, age, econ, closed)


class ScannerTests(SimpleTestCase):
    def test_perfect_candidate(self):
        r = run()
        self.assertEqual((r["status"], r["score"], r["quality"], r["regime"]),
                         ("candidate", 100.0, "high", "trending_up"))

    def test_hard_gates_reject(self):
        self.assertIn("closed", run(closed=True)["reasons"][0].lower())
        self.assertEqual(run(closed=True)["status"], "rejected")
        self.assertEqual(run(econ="blocked")["status"], "rejected")
        self.assertIn("stale", run(age=100000)["reasons"][0])
        poor = {t: {"rating": "poor", "cost_ratio": 0.4} for t in TF_ORDER}
        self.assertEqual(run(suit=poor)["status"], "rejected")

    def test_caution_penalty_and_unknown_cap(self):
        self.assertEqual(run(econ="caution")["score"], 90.0)
        r = run(econ="unknown")
        self.assertEqual((r["score"], r["quality"]), (100.0, "medium"))
        self.assertEqual([quality_of(49.9, "clear"), quality_of(50, "clear"),
                          quality_of(70, "clear")], ["low", "medium", "high"])

    def test_no_bias_and_no_data(self):
        per = {t: mk() for t in TF_ORDER}
        per["M15"] = mk(bias="neutral")
        r = run(per=per)
        self.assertEqual((r["status"], r["score"]), ("no_bias", None))
        per["M15"] = {"available": False, "reason": "x"}
        self.assertEqual(run(per=per)["status"], "no_data")

    def test_higher_timeframes_against_reduce_score(self):
        per = {t: mk() for t in TF_ORDER}
        per["D1"] = mk(bias="bearish")
        per["W1"] = mk(bias="bearish")
        self.assertEqual(run(per=per)["components"][0]["points"], 7.0)

    def test_sessions(self):
        self.assertEqual(market_sessions(datetime(2026, 12, 19, 12, tzinfo=tz.utc)), ([], True))
        self.assertEqual(market_sessions(datetime(2026, 12, 23, 14, tzinfo=tz.utc)),
                         (["London", "New York"], False))
        s, closed = market_sessions(datetime(2026, 12, 20, 22, tzinfo=tz.utc))
        self.assertFalse(closed)
        self.assertIn("Sydney", s)

    def test_volatility_label_and_regime(self):
        self.assertEqual(volatility_label(pd.Series(np.arange(1.0, 101))), "high")
        self.assertEqual(volatility_label(pd.Series(np.arange(100.0, 0, -1))), "low")
        self.assertIsNone(volatility_label(pd.Series([1.0] * 10)))
        self.assertEqual(regime_of("consolidation"), "ranging")
        self.assertEqual(regime_of("transition_to_down"), "transition")
        self.assertEqual(regime_of("nonsense"), "undetermined")