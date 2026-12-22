from django.test import TestCase

# Create your tests here.
from django.test import SimpleTestCase

from .builder import aggregate, m1_from_ticks

B = 1_700_000_040          # divisible by 60
A = 1_700_000_100          # divisible by 300 and 900


def ticks_every(start, stop, price_fn=lambda i: 1.1 + i * 0.0001, every=5):
    return [(t, price_fn(i)) for i, t in enumerate(range(start, stop, every))]


class TickBuilderTests(SimpleTestCase):
    def test_complete_minute(self):
        out = m1_from_ticks(ticks_every(B, B + 60), now_epoch=B + 70)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["open_time"], B)
        self.assertAlmostEqual(out[0]["open"], 1.1)
        self.assertAlmostEqual(out[0]["close"], 1.1 + 11 * 0.0001)
        self.assertAlmostEqual(out[0]["high"], out[0]["close"])
        self.assertAlmostEqual(out[0]["low"], 1.1)

    def test_not_built_before_grace(self):
        self.assertEqual(m1_from_ticks(ticks_every(B, B + 60), now_epoch=B + 65), [])

    def test_gap_inside_minute_rejected(self):
        t = [(B, 1.1), (B + 5, 1.1), (B + 50, 1.1), (B + 55, 1.1)]
        self.assertEqual(m1_from_ticks(t, B + 70), [])

    def test_late_first_tick_rejected(self):
        self.assertEqual(m1_from_ticks(ticks_every(B + 30, B + 60), B + 70), [])

    def test_early_last_tick_rejected(self):
        self.assertEqual(m1_from_ticks(ticks_every(B, B + 20), B + 70), [])


def m1_rows(start, count, skip=()):
    return [{"open_time": start + 60 * i, "open": 1 + i, "high": 2 + i,
             "low": 0 + i, "close": 1.5 + i} for i in range(count) if i not in skip]


class AggregateTests(SimpleTestCase):
    def test_m5_from_five_m1(self):
        out = aggregate(m1_rows(A, 5), 300, A + 400)
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["open"], out[0]["close"], out[0]["high"], out[0]["low"]),
                         (1, 5.5, 6, 0))

    def test_missing_minute_blocks_candle(self):
        self.assertEqual(aggregate(m1_rows(A, 5, skip={2}), 300, A + 400), [])

    def test_open_period_not_built(self):
        self.assertEqual(aggregate(m1_rows(A, 5), 300, A + 305), [])

    def test_m15_and_three_m5(self):
        rows = m1_rows(A, 15)
        self.assertEqual(len(aggregate(rows, 300, A + 1000)), 3)
        m15 = aggregate(rows, 900, A + 1000)
        self.assertEqual((len(m15), m15[0]["open_time"]), (1, A))