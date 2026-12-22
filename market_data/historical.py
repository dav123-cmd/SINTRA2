import calendar
from datetime import datetime

import numpy as np

from .builder import STEPS, aggregate

PIP = 0.0001  # EUR/USD style pairs only
FORMATS = ["%Y%m%d %H%M%S", "%d.%m.%Y %H:%M:%S.%f", "%d.%m.%Y %H:%M:%S",
           "%Y.%m.%d %H:%M", "%Y.%m.%d %H:%M:%S", "%Y-%m-%d %H:%M:%S",
           "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"]
# Thresholds are conventions, not tested values.
MAX_CLOSED_SHARE = 0.005
MAX_MEDIAN_PIPS = 1.0
MIN_OVERLAP_HOURS = 50
MIN_SHARE = 0.8
FAR_FUTURE = 10 ** 12


def detect_delim(s):
    for d in (";", ",", "\t"):
        if d in s:
            return d
    return None


def try_time(fields):
    """Returns (naive datetime, number of time columns, format) or None."""
    for ncols in (1, 2):
        if len(fields) < ncols + 4:
            continue
        text = " ".join(fields[:ncols])
        for fmt in FORMATS:
            try:
                return datetime.strptime(text, fmt), ncols, fmt
            except ValueError:
                pass
    return None


def parse_lines(lines, tz_offset_hours=0.0, start_epoch=None, end_epoch=None):
    """Read minute rows. The file's timestamps are local time at a FIXED offset from UTC:
    utc = local - offset. Returns rows as (epoch, open, high, low, close), ascending."""
    st = {"lines": 0, "blank": 0, "header": 0, "unparseable": 0, "bad_ohlc": 0,
          "duplicates": 0, "not_minute_aligned": 0, "outside_range": 0, "samples": []}
    shift = int(round(tz_offset_hours * 3600))
    layout, rows = None, {}

    def bad(s):
        st["unparseable"] += 1
        if len(st["samples"]) < 3:
            st["samples"].append(s[:80])

    for line in lines:
        st["lines"] += 1
        s = line.strip()
        if not s:
            st["blank"] += 1
            continue
        if layout is None:
            d = detect_delim(s)
            f = [x.strip() for x in s.split(d)] if d else []
            tm = try_time(f) if f else None
            if tm is None:
                if not rows and st["header"] < 2:
                    st["header"] += 1
                else:
                    bad(s)
                continue
            layout = (d, tm[1], tm[2])
        d, ncols, fmt = layout
        f = [x.strip() for x in s.split(d)]
        if len(f) < ncols + 4:
            bad(s)
            continue
        try:
            dt = datetime.strptime(" ".join(f[:ncols]), fmt)
            o, h, l, c = (float(x) for x in f[ncols:ncols + 4])
        except ValueError:
            bad(s)
            continue
        if dt.second != 0:
            st["not_minute_aligned"] += 1
            continue
        t = calendar.timegm(dt.timetuple()) - shift
        if (start_epoch is not None and t < start_epoch) or (end_epoch is not None and t > end_epoch):
            st["outside_range"] += 1
            continue
        if min(o, h, l, c) <= 0 or h < max(o, c) or l > min(o, c):
            st["bad_ohlc"] += 1
            continue
        if t in rows:
            st["duplicates"] += 1
            continue
        rows[t] = (t, o, h, l, c)
    return {"rows": [rows[k] for k in sorted(rows)], "stats": st}


def to_m1(rows):
    return [{"open_time": t, "open": o, "high": h, "low": l, "close": c}
            for t, o, h, l, c in rows]


def derive(m1, min_share=MIN_SHARE):
    return {tf: aggregate(m1, step, FAR_FUTURE, min_share) for tf, step in STEPS.items()}


def closed_share(epochs):
    """Share of rows inside a deliberately narrow weekend window: all of Saturday, Friday
    from 23:00 UTC, Sunday before 20:00 UTC. It is narrow so that winter and summer market
    hours both pass, while a wrong time zone offset pushes many rows into it."""
    e = np.asarray(epochs, dtype=np.int64)
    if len(e) == 0:
        return 0.0
    wd = (e // 86400 + 3) % 7  # 1970-01-01 was a Thursday; Monday = 0
    hr = (e % 86400) // 3600
    return float(((wd == 5) | ((wd == 4) & (hr >= 23)) | ((wd == 6) & (hr < 20))).mean())


def gap_report(rows):
    d = np.diff(np.array([r[0] for r in rows], dtype=np.int64)) if len(rows) > 1 else np.array([])
    return {"gaps_10min_to_3h": int(((d > 600) & (d <= 10800)).sum()),
            "gaps_over_3h": int((d > 10800).sum())}


def overlap_stats(file_close, stored_close, shift_hours=0):
    diffs = []
    for t, c in file_close.items():
        s = stored_close.get(t + shift_hours * 3600)
        if s is not None:
            diffs.append(abs(float(c) - float(s)) / PIP)
    if len(diffs) < MIN_OVERLAP_HOURS:
        return None
    a = np.array(diffs)
    return {"n": int(len(a)), "median": float(np.median(a)),
            "p95": float(np.percentile(a, 95))}


def best_shift(file_close, stored_close, max_shift=12):
    res = {}
    for k in range(-max_shift, max_shift + 1):
        st = overlap_stats(file_close, stored_close, k)
        if st:
            res[k] = st["median"]
    return (min(res, key=res.get), res) if res else None


def verify(file_close, stored_close, closed, tz_offset_hours=0.0):
    out = {"closed_share": closed, "overlap": None, "best_shift": None,
           "problems": [], "verified": False}
    if closed > MAX_CLOSED_SHARE:
        out["problems"].append(
            f"{closed * 100:.1f}% of rows fall inside the weekend closure, so the time zone "
            "offset is probably wrong.")
    st = overlap_stats(file_close, stored_close, 0)
    out["overlap"] = st
    if st is None:
        return out
    if st["median"] > MAX_MEDIAN_PIPS:
        msg = (f"Hourly closes differ from the stored candles by a median of {st['median']:.2f} "
               f"pips over {st['n']} hours (limit {MAX_MEDIAN_PIPS}). Either the time zone "
               "offset is wrong or the price feed is too different to mix.")
        b = best_shift(file_close, stored_close)
        if b is not None:
            k, med = b[0], b[1][b[0]]
            out["best_shift"] = {"hours": k, "median": med}
            if k != 0 and med < 0.5 * st["median"]:
                msg += (f" A shift of {k:+d} hours fits far better: try "
                        f"--tz-offset-hours {tz_offset_hours - k:g}.")
        out["problems"].append(msg)
    out["verified"] = not out["problems"]
    return out