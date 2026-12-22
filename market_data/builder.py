MAX_TICK_GAP = 20  # seconds; a tuning convention, not a tested value
GRACE = 10         # seconds to wait after a bucket closes
STEPS = {"M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}
import math

def m1_from_ticks(ticks, now_epoch, max_gap=MAX_TICK_GAP):
    """ticks: list of (epoch, price), ascending. Returns only minutes that are
    closed and demonstrably covered by ticks from start to end."""
    buckets = {}
    for e, p in ticks:
        buckets.setdefault(e - e % 60, []).append((e, p))
    out = []
    for start, pts in sorted(buckets.items()):
        end = start + 60
        if now_epoch < end + GRACE:
            continue
        if pts[0][0] - start > max_gap or end - pts[-1][0] > max_gap:
            continue
        if any(b[0] - a[0] > max_gap for a, b in zip(pts, pts[1:])):
            continue
        prices = [p for _, p in pts]
        out.append({"open_time": start, "open": prices[0], "high": max(prices),
                    "low": min(prices), "close": prices[-1]})
    return out


def aggregate(m1, step, now_epoch, min_share=1.0):
    """m1: dicts with open_time/open/high/low/close. A candle is produced only when the
    period has closed and at least min_share of its M1 candles are present. The live
    builder keeps min_share=1.0 (every minute). Imported history may use less, because a
    missing minute in a historical file means no ticks were recorded."""
    per = step // 60
    need = max(1, math.ceil(per * min_share - 1e-9))
    groups = {}
    for c in m1:
        groups.setdefault(c["open_time"] - c["open_time"] % step, {})[c["open_time"]] = c
    out = []
    for start, g in sorted(groups.items()):
        if now_epoch < start + step + GRACE or len(g) < need:
            continue
        cs = [g[k] for k in sorted(g)]
        out.append({"open_time": start, "open": cs[0]["open"], "close": cs[-1]["close"],
                    "high": max(c["high"] for c in cs), "low": min(c["low"] for c in cs)})
    return out