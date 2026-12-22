from datetime import datetime, timedelta, timezone as tz
from unittest.mock import patch

import requests
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from .calendar_sync import (CalendarError, external_id, normalise, parse, parse_time,
                            store, sync_once)
from .economic import economic_snapshot
from .models import CalendarSync, EconomicEvent

W = datetime(2026, 12, 23, 13, 30, tzinfo=tz.utc)

FINNHUB = {"economicCalendar": [
    {"actual": None, "country": "US", "estimate": 2.9, "event": "CPI YoY", "impact": "high",
     "prev": 3.0, "time": "2026-12-23 13:30:00", "unit": "%"},
    {"country": "DE", "event": "Ifo Index", "impact": "medium", "time": "2026-12-23 09:00:00"},
    {"country": "BR", "event": "Unrelated", "impact": "high", "time": "2026-12-23 09:00:00"},
    {"country": "JP", "event": "Unrated", "impact": "", "time": "2026-12-23 09:00:00"},
    {"country": "US", "event": "Date only", "impact": "high", "time": "2026-12-23"},
    "junk"]}

FMP = [
    {"date": "2026-12-23 13:30:00", "country": "US", "currency": "USD", "event": "CPI",
     "impact": "High", "estimate": 2.9, "previous": 3.0, "actual": None},
    {"date": "2026-12-23 08:00:00", "country": "CN", "currency": "CNY", "event": "PMI", "impact": "Low"},
    {"date": "2026-12-23 08:00:00", "country": "GB", "event": "Rate Decision", "impact": "High"}]


class ParseTests(SimpleTestCase):
    def test_time_parsing(self):
        self.assertEqual(parse_time("2026-12-23 13:30:00"), W)
        self.assertEqual(parse_time("2026-12-23T13:30:00Z"), W)
        self.assertEqual(parse_time("2026-12-23T15:30:00+02:00"), W)
        self.assertIsNone(parse_time("2026-12-23"))
        self.assertIsNone(parse_time(""))
        self.assertIsNone(parse_time("garbage-not-a-time"))

    def test_finnhub_rows_and_skip_counts(self):
        p = parse("finnhub", FINNHUB)
        self.assertEqual([(r["currency"], r["impact"], r["title"]) for r in p["rows"]],
                         [("USD", "high", "CPI YoY"), ("EUR", "medium", "Ifo Index")])
        self.assertEqual(p["skipped"], {"unknown_country": 1, "unrated": 1, "no_time": 1,
                                        "malformed": 1})
        self.assertEqual((p["fetched"], p["time_ok"], p["max_time"]), (6, 4, W))
        self.assertEqual((p["rows"][0]["forecast"], p["rows"][0]["previous"],
                          p["rows"][0]["actual"]), ("2.9", "3.0", ""))

    def test_fmp_uses_row_currency_then_country_and_skips_other_currencies(self):
        p = parse("fmp", FMP)
        self.assertEqual([(r["currency"], r["title"]) for r in p["rows"]],
                         [("USD", "CPI"), ("GBP", "Rate Decision")])
        self.assertEqual(p["skipped"], {"other_currency": 1})

    def test_error_and_unrecognised_shapes(self):
        with self.assertRaises(CalendarError):
            parse("fmp", {"Error Message": "Limit Reach"})
        with self.assertRaises(CalendarError):
            parse("finnhub", {"something": []})
        with self.assertRaises(CalendarError):
            parse("finnhub", [])

    def test_external_id_is_stable_and_specific(self):
        a = external_id("fmp", "USD", "CPI", W)
        self.assertEqual(a, external_id("fmp", "USD", "cpi", W))
        self.assertNotEqual(a, external_id("fmp", "USD", "CPI", W + timedelta(hours=1)))
        self.assertNotEqual(a, external_id("finnhub", "USD", "CPI", W))
        self.assertNotEqual(a, external_id("fmp", "EUR", "CPI", W))


def row(title="Retail Sales", when=None, impact="high", cur="USD"):
    return {"when": when, "title": title, "currency": cur, "impact": impact,
            "forecast": "", "previous": "", "actual": ""}


class StoreTests(TestCase):
    def setUp(self):
        self.now = timezone.now()

    def test_idempotent_and_updates_actual_values(self):
        t = self.now + timedelta(hours=5)
        self.assertEqual(store("fmp", [row(when=t)], self.now), (1, 0, 0))
        again = row(when=t)
        again["actual"] = "0.4"
        self.assertEqual(store("fmp", [again], self.now), (0, 1, 0))
        self.assertEqual(EconomicEvent.objects.count(), 1)
        self.assertEqual(EconomicEvent.objects.get().actual, "0.4")

    def test_same_day_reschedule_replaces_the_old_row(self):
        t = (self.now + timedelta(days=2)).replace(hour=10, minute=0, second=0, microsecond=0)
        store("fmp", [row(when=t)], self.now)
        store("fmp", [row(when=t + timedelta(hours=2))], self.now)
        self.assertEqual(EconomicEvent.objects.count(), 1)
        self.assertEqual(EconomicEvent.objects.get().scheduled_at, t + timedelta(hours=2))

    def test_distinct_events_and_other_providers_are_never_removed(self):
        t = (self.now + timedelta(days=2)).replace(hour=10, minute=0, second=0, microsecond=0)
        EconomicEvent.objects.create(provider="manual", title="Retail Sales", currency="USD",
                                     impact="high", scheduled_at=t)
        store("fmp", [row(when=t), row("Other Release", t + timedelta(hours=1))], self.now)
        store("fmp", [row(when=t), row("Other Release", t + timedelta(hours=1))], self.now)
        self.assertEqual(EconomicEvent.objects.count(), 3)
        store("fmp", [row("Third", t + timedelta(hours=3))], self.now)
        self.assertEqual(EconomicEvent.objects.count(), 4)  # unseen events elsewhere stay


class Resp:
    def __init__(self, payload=None, status=200):
        self.status_code, self._p = status, payload

    def json(self):
        if isinstance(self._p, Exception):
            raise self._p
        return self._p


def fmp_payload(now):
    t = lambda h: (now + timedelta(hours=h)).strftime("%Y-%m-%d %H:%M:%S")
    return [
        {"date": t(48), "country": "US", "currency": "USD", "event": "CPI", "impact": "High"},
        {"date": t(72), "country": "DE", "currency": "EUR", "event": "ZEW", "impact": "Medium"},
        {"date": t(300), "country": "US", "currency": "USD", "event": "Claims", "impact": "Low"}]


@override_settings(FINNHUB_API_KEY="secret~+removed", FMP_API_KEY="secret~+removed",
                   CALENDAR_PROVIDERS=["finnhub", "fmp"])
class SyncTests(TestCase):
    def setUp(self):
        self.now = timezone.now()

    def route(self, finnhub, fmp):
        def get(url, params=None, headers=None, timeout=None):
            r = finnhub if "finnhub" in url else fmp
            if isinstance(r, Exception):
                raise r
            return r
        p = patch("intelligence.calendar_sync.requests.get", side_effect=get)
        p.start()
        self.addCleanup(p.stop)

    def test_refused_provider_falls_through_to_the_next(self):
        self.route(Resp(status=403), Resp(fmp_payload(self.now)))
        r = sync_once(self.now)
        self.assertTrue(r["ok"])
        self.assertEqual([(a["provider"], a["status"]) for a in r["attempts"]],
                         [("finnhub", "failed"), ("fmp", "success")])
        self.assertIn("plan does not include", r["attempts"][0]["detail"])
        self.assertEqual(EconomicEvent.objects.filter(provider="fmp").count(), 3)
        syncs = list(CalendarSync.objects.order_by("id"))
        self.assertEqual([s.status for s in syncs], ["failed", "success"])
        self.assertEqual(syncs[1].max_event_time, (self.now + timedelta(hours=300)).replace(microsecond=0))

    def test_first_working_provider_stops_the_chain(self):
        self.route(Resp({"economicCalendar": [
            {"country": "US", "event": "CPI", "impact": "high",
             "time": (self.now + timedelta(hours=30)).strftime("%Y-%m-%d %H:%M:%S")}]}),
            Resp(status=500))
        r = sync_once(self.now)
        self.assertEqual(len(r["attempts"]), 1)
        self.assertEqual(EconomicEvent.objects.get().provider, "finnhub")

    def test_total_failure_changes_nothing_and_leaks_no_key(self):
        EconomicEvent.objects.create(provider="fmp", external_id="keep", title="Keep",
                                     currency="USD", impact="high",
                                     scheduled_at=self.now + timedelta(days=1))
        boom = requests.ConnectionError("Max retries exceeded with url: /x?apikey=secret~+removed&token=secret~+removed")
        self.route(boom, boom)
        r = sync_once(self.now)
        self.assertFalse(r["ok"])
        self.assertEqual(EconomicEvent.objects.count(), 1)
        text = " ".join(CalendarSync.objects.values_list("detail", flat=True)) + str(r)
        self.assertNotIn("secret~+removed", text)
        self.assertNotIn("secret~+removed", text)
        self.assertIn("ConnectionError", text)

    def test_empty_unreadable_and_rate_limited_responses_fail_clearly(self):
        self.route(Resp({"economicCalendar": []}), Resp([{"foo": 1, "bar": 2}]))
        r = sync_once(self.now)
        self.assertIn("no events", r["attempts"][0]["detail"])
        self.assertIn("Fields seen: bar, foo", r["attempts"][1]["detail"])
        self.route(Resp(status=429), Resp(ValueError("x")))
        r = sync_once(self.now, providers=["finnhub", "fmp"])
        self.assertIn("429", r["attempts"][0]["detail"])
        self.assertIn("not JSON", r["attempts"][1]["detail"])

    @override_settings(FINNHUB_API_KEY="", FMP_API_KEY="")
    def test_missing_keys_and_unknown_provider(self):
        r = sync_once(self.now, providers=["finnhub", "bogus"])
        self.assertFalse(r["ok"])
        self.assertEqual([a["detail"] for a in r["attempts"]],
                         ["No API key configured.", "Unknown provider."])
        self.assertFalse(sync_once(self.now, providers=[])["ok"])

    def test_coverage_comes_from_syncs_and_lapses(self):
        eco = lambda when: economic_snapshot("frxEURUSD", when)
        EconomicEvent.objects.create(provider="finnhub", external_id="x", title="Far", currency="USD",
                                     impact="low", scheduled_at=self.now + timedelta(days=30))
        self.assertEqual(eco(self.now)["calendar_status"], "no_data")  # API rows alone are not coverage
        self.route(Resp(status=403), Resp(fmp_payload(self.now)))
        sync_once(self.now)
        self.assertEqual(eco(self.now + timedelta(hours=1))["calendar_status"], "ok")
        self.assertEqual(eco(self.now + timedelta(hours=1))["risk"], "clear")
        late = eco(self.now + timedelta(hours=26))
        self.assertEqual((late["calendar_status"], late["risk"]), ("stale", "unknown"))

    def test_an_imminent_high_impact_event_blocks_after_a_sync(self):
        payload = fmp_payload(self.now)
        payload.append({"date": (self.now + timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S"),
                        "country": "US", "currency": "USD", "event": "NFP", "impact": "High"})
        self.route(Resp(status=403), Resp(payload))
        sync_once(self.now)
        snap = economic_snapshot("frxEURUSD", self.now)
        self.assertEqual(snap["risk"], "blocked")
        self.assertEqual(snap["active"][0]["title"], "NFP")

    def test_csv_imported_coverage_still_works(self):
        EconomicEvent.objects.create(provider="csv", external_id="1", title="x", currency="USD",
                                     impact="low", scheduled_at=self.now + timedelta(days=3))
        self.assertEqual(economic_snapshot("frxEURUSD", self.now)["calendar_status"], "ok")