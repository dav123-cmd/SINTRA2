from datetime import timedelta

from django.db.models import Max, Q
from django.utils import timezone
from datetime import timedelta

from django.db.models import Max
from django.utils import timezone

from .models import CalendarSync, EconomicEvent
from .models import EconomicEvent

# Minutes before and after the scheduled time. These are conventions, not tested values.
WINDOWS = {"high": (30, 15), "medium": (15, 5)}
MIN_COVERAGE_HOURS = 24

API_PROVIDERS = ("finnhub", "fmp")
SYNC_VALID_HOURS = MIN_COVERAGE_HOURS + 24  # coverage lapses 24 hours after the last good sync


def sync_coverage():
    """How far the latest successful API sync can vouch for the calendar."""
    s = CalendarSync.objects.filter(status="success").first()
    if s is None or s.max_event_time is None or s.window_end is None:
        return None
    return min(s.window_end, s.max_event_time,
               s.created_at + timedelta(hours=SYNC_VALID_HOURS))

def currencies_for(symbol):
    s = symbol[3:] if symbol.startswith("frx") else symbol
    return [s[:3].upper(), s[3:].upper()] if len(s) == 6 else []


def _row(e, **extra):
    return {
        "title": e["title"], "currency": e["currency"], "impact": e["impact"],
        "category": e.get("category", "economic"),
        "scheduled_at": e["scheduled_at"].isoformat(),
        "forecast": e.get("forecast", ""), "previous": e.get("previous", ""),
        "actual": e.get("actual", ""), **extra,
    }


def assess(events, now, covered_until):
    """events: dicts already filtered to the instrument's currencies."""
    active, upcoming = [], []
    for e in events:
        w = WINDOWS.get(e["impact"])
        t = e["scheduled_at"]
        if t > now:
            upcoming.append(e)
        if not w:
            continue
        if t - timedelta(minutes=w[0]) <= now <= t + timedelta(minutes=w[1]):
            active.append(_row(
                e, phase="before" if now < t else "after",
                minutes_to_event=round((t - now).total_seconds() / 60, 1),
                window_ends=(t + timedelta(minutes=w[1])).isoformat(),
            ))
    upcoming.sort(key=lambda e: e["scheduled_at"])
    next_high = next((e for e in upcoming if e["impact"] == "high"), None)

    if covered_until is None:
        calendar = "no_data"
    elif covered_until < now + timedelta(hours=MIN_COVERAGE_HOURS):
        calendar = "stale"
    else:
        calendar = "ok"

    if any(a["impact"] == "high" for a in active):
        risk = "blocked"
    elif active:
        risk = "caution"
    elif calendar != "ok":
        risk = "unknown"
    else:
        risk = "clear"

    return {
        "risk": risk,
        "calendar_status": calendar,
        "covered_until": covered_until.isoformat() if covered_until else None,
        "active": active,
        "next_high": _row(next_high) if next_high else None,
        "upcoming": [_row(e) for e in upcoming[:8]],
        "note": "Windows: high impact 30 min before to 15 min after, medium 15 before "
                "to 5 after. 'unknown' means the calendar does not cover the next 24 "
                "hours, so absence of events is not evidence of safety.",
    }


def economic_snapshot(symbol, now=None):
    now = now or timezone.now()
    cur = currencies_for(symbol) + ["ALL"]
    qs = EconomicEvent.objects.filter(
        currency__in=cur,
        scheduled_at__gte=now - timedelta(hours=1),
        scheduled_at__lte=now + timedelta(days=7),
    ).values("title", "currency", "impact", "category", "scheduled_at",
             "forecast", "previous", "actual")
    imported = (EconomicEvent.objects.exclude(provider__in=["manual", *API_PROVIDERS])
                .filter(currency__in=cur).aggregate(m=Max("scheduled_at"))["m"])
    synced = sync_coverage()
    covered = max((c for c in (imported, synced) if c is not None), default=None)
    return assess(list(qs), now, covered)