import hashlib
import re
from datetime import datetime, timedelta, timezone as dt_tz

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core.logging_utils import get_logger

from .economic import API_PROVIDERS
from .models import CalendarSync, EconomicEvent

log = get_logger("calendar")

TIMEOUT = 20
WINDOW_DAYS = 14
LOOKBACK_HOURS = 24   # so yesterday's rows get their actual values filled in
SUPPORTED = {"USD", "EUR", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD"}
# Convention: country codes map to the currency they move. Individual euro-area
# countries map to EUR so their releases can block EUR pairs. Unlisted countries are skipped.
COUNTRY_CURRENCY = {
    "US": "USD", "USA": "USD", "EU": "EUR", "EMU": "EUR", "EZ": "EUR", "EA": "EUR",
    "DE": "EUR", "FR": "EUR", "IT": "EUR", "ES": "EUR", "GB": "GBP", "UK": "GBP",
    "JP": "JPY", "CH": "CHF", "AU": "AUD", "NZ": "NZD", "CA": "CAD",
}
FIELDS = {
    # Field names follow the providers' documented response shapes.
    "finnhub": lambda it: {"time": it.get("time"), "country": it.get("country"),
                           "currency": None, "title": it.get("event"),
                           "impact": it.get("impact"), "forecast": it.get("estimate"),
                           "previous": it.get("prev"), "actual": it.get("actual")},
    "fmp": lambda it: {"time": it.get("date"), "country": it.get("country"),
                       "currency": it.get("currency"), "title": it.get("event"),
                       "impact": it.get("impact"), "forecast": it.get("estimate"),
                       "previous": it.get("previous"), "actual": it.get("actual")},
}


class CalendarError(Exception):
    """A provider attempt failed for a stated reason. Messages never contain keys."""


def parse_time(v):
    """Providers publish UTC. Timestamps without a zone are read as UTC."""
    if not v:
        return None
    s = str(v).strip().replace("Z", "+00:00")
    if len(s) < 16:  # a bare date has no release time, so it cannot drive a window
        return None
    try:
        d = datetime.fromisoformat(s.replace(" ", "T", 1))
    except ValueError:
        return None
    return d.replace(tzinfo=dt_tz.utc) if d.tzinfo is None else d.astimezone(dt_tz.utc)


def norm_impact(v):
    s = str(v or "").strip().lower()
    return s if s in ("low", "medium", "high") else None


def currency_of(f):
    c = str(f.get("currency") or "").strip().upper()
    if len(c) == 3 and c.isalpha():
        return c
    return COUNTRY_CURRENCY.get(str(f.get("country") or "").strip().upper())


def clean(v):
    return "" if v is None else str(v)[:50]


def external_id(provider, currency, title, when):
    raw = f"{provider}|{currency}|{title.lower()}|{when.isoformat()}"
    return hashlib.sha1(raw.encode()).hexdigest()


def normalise(provider, items):
    skipped, rows, time_ok, max_time = {}, [], 0, None

    def skip(k):
        skipped[k] = skipped.get(k, 0) + 1

    for it in items:
        if not isinstance(it, dict):
            skip("malformed")
            continue
        f = FIELDS[provider](it)
        when = parse_time(f["time"])
        if when is None:
            skip("no_time")
            continue
        time_ok += 1
        if max_time is None or when > max_time:
            max_time = when
        title = re.sub(r"\s+", " ", str(f["title"] or "")).strip()[:200]
        if not title:
            skip("no_title")
            continue
        impact = norm_impact(f["impact"])
        if impact is None:
            skip("unrated")
            continue
        cur = currency_of(f)
        if cur is None:
            skip("unknown_country")
            continue
        if cur not in SUPPORTED:
            skip("other_currency")
            continue
        rows.append({"when": when, "title": title, "currency": cur, "impact": impact,
                     "forecast": clean(f["forecast"]), "previous": clean(f["previous"]),
                     "actual": clean(f["actual"])})
    first = next((i for i in items if isinstance(i, dict)), {})
    return {"fetched": len(items), "time_ok": time_ok, "max_time": max_time, "rows": rows,
            "skipped": skipped, "fields": sorted(first.keys())[:12]}


def parse(provider, payload):
    if provider == "finnhub":
        items = payload.get("economicCalendar") if isinstance(payload, dict) else None
    else:
        if isinstance(payload, dict):
            raise CalendarError("The provider returned an error message instead of events.")
        items = payload
    if not isinstance(items, list):
        raise CalendarError("Unrecognised response format.")
    return normalise(provider, items)


def fetch(provider, start, end):
    window = {"from": start.date().isoformat(), "to": end.date().isoformat()}
    if provider == "finnhub":
        key = settings.FINNHUB_API_KEY
        url, params, headers = ("https://finnhub.io/api/v1/calendar/economic", window,
                                {"X-Finnhub-Token": key})
    else:
        key = settings.FMP_API_KEY
        url = "https://financialmodelingprep.com/stable/economic-calendar"
        params, headers = {**window, "apikey": key}, {}
    if not key:
        raise CalendarError("No API key configured.")
    try:
        r = requests.get(url, params=params, headers=headers, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise CalendarError(f"Request failed ({type(exc).__name__}).")  # never the URL
    if r.status_code in (401, 402, 403):
        raise CalendarError(f"Access refused (HTTP {r.status_code}): the key is invalid or "
                            "this plan does not include the economic calendar.")
    if r.status_code == 429:
        raise CalendarError("Rate limited (HTTP 429).")
    if r.status_code != 200:
        raise CalendarError(f"HTTP {r.status_code}.")
    try:
        return r.json()
    except ValueError:
        raise CalendarError("The response was not JSON.")


def store(provider, rows, now):
    created = updated = removed = 0
    groups = {}
    with transaction.atomic():
        for r in rows:
            ext = external_id(provider, r["currency"], r["title"], r["when"])
            _, was_created = EconomicEvent.objects.update_or_create(
                provider=provider, external_id=ext,
                defaults={"title": r["title"], "currency": r["currency"],
                          "category": "economic", "impact": r["impact"],
                          "scheduled_at": r["when"], "forecast": r["forecast"],
                          "previous": r["previous"], "actual": r["actual"]})
            created += was_created
            updated += not was_created
            groups.setdefault((r["currency"], r["title"], r["when"].date()), set()).add(ext)
        # A release rescheduled within its day has a new id. Remove only the unseen
        # future siblings of an event the provider just returned, never anything else.
        for (cur, title, day), ids in groups.items():
            removed += (EconomicEvent.objects
                        .filter(provider=provider, currency=cur, title__iexact=title,
                                scheduled_at__gt=now, scheduled_at__date=day)
                        .exclude(external_id__in=ids).delete()[0])
    return created, updated, removed


def sync_once(now=None, providers=None):
    now = now or timezone.now()
    providers = list(providers or settings.CALENDAR_PROVIDERS)
    start, end = now - timedelta(hours=LOOKBACK_HOURS), now + timedelta(days=WINDOW_DAYS)
    attempts, ok = [], False
    for p in providers:
        base = {"provider": p, "window_start": start, "window_end": end}
        try:
            if p not in API_PROVIDERS:
                raise CalendarError("Unknown provider.")
            parsed = parse(p, fetch(p, start, end))
            n = parsed["fetched"]
            if n == 0:
                raise CalendarError("The provider returned no events for the window.")
            if parsed["time_ok"] == 0:
                raise CalendarError(f"None of {n} rows had a readable time. Fields seen: "
                                    + ", ".join(parsed["fields"]))
            if not parsed["rows"]:
                raise CalendarError(f"None of {n} rows were usable (skipped: {parsed['skipped']}).")
            created, updated, removed = store(p, parsed["rows"], now)
            detail = (f"{len(parsed['rows'])} events kept of {n}; {created} new, {updated} "
                      f"updated, {removed} rescheduled duplicates removed.")
            CalendarSync.objects.create(
                **base, status="success", fetched=n, parsed=len(parsed["rows"]),
                created_count=created, updated_count=updated, removed_count=removed,
                skipped=parsed["skipped"], max_event_time=parsed["max_time"], detail=detail)
            attempts.append({"provider": p, "status": "success", "detail": detail})
            log.info("calendar synced", extra={"fields": {"provider": p, "kept": len(parsed["rows"])}})
            ok = True
            break
        except Exception as exc:
            detail = str(exc) if isinstance(exc, CalendarError) else f"Unexpected {type(exc).__name__}."
            CalendarSync.objects.create(**base, status="failed", detail=detail[:300])
            attempts.append({"provider": p, "status": "failed", "detail": detail})
            log.warning("calendar sync failed", extra={"fields": {"provider": p, "detail": detail}})
    if not providers:
        attempts.append({"provider": "-", "status": "failed", "detail": "No providers configured."})
    return {"ok": ok, "attempts": attempts}