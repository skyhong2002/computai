"""Check the on-engine join and rolling 30-day totals without contacting any engine."""
import json
import unittest
from tests import helpers


class Alias(unittest.TestCase):
    def setUp(self):
        self.m = helpers.load()
        self.db = self.m.open_ledger(":memory:")
        self.addCleanup(self.db.close)
        self.ms = [dict(name=name, gateway_log="log", gateway_alias="sky-fast") for name in ("a", "b")]
        self.start = self.m.local_ts(2026, 12, 13)

    def test_opt_in_and_reject_bad_data(self):
        for alias in ("", "foo'; exit"):
            self.assertNotIn("sky-fast-usage.json", self.m.remote_script([], {"path": "log", "alias": alias}))
        script = self.m.remote_script([], {"path": "log", "alias": "sky-fast"})
        self.assertIn("sky-fast-usage.json", script)
        self.assertNotIn("management.key", script)
        with open(helpers.fixture("gateway", "meter.json")) as f:
            d = json.load(f)
        for val in (-1, True, "bad", 2**55):
            d["calls"] = {"600": [1, val]}
            self.assertIsNone(self.m.parse_meter(json.dumps(d)))

    def test_deduplicate_include_yesterday_and_mark_stale(self):
        t = self.start + 600
        calls = {str(self.start-600): [24,2], str(self.start): [3,0], str(t): [1,1]}
        meter = dict(calls=calls, sampled=t, updated=t, since=t, calls_since=t-1200, reset=0, usage={}, gap=0)
        for name in ("a", "b", "a"):
            self.m.record_alias(self.db, name, meter)
        report = lambda ts: self.m.alias_report(self.db, self.ms, ts)["sky-fast"]
        row = report(t)
        self.assertEqual((row["ok"], row["failed"], row["fresh"], row["partial"]), (56, 6, 2, False))
        self.assertTrue(report(t+301)["partial"])
        self.m.record_alias(self.db, "b", dict(meter, reset=t))
        self.assertTrue(report(t+10)["partial"])
        self.assertEqual(report(t+86400)["ok"], 56)
        self.assertEqual(report(t+30*86400-600)["ok"], 2)
        self.assertEqual(report(t+30*86400)["ok"], 0)

    def test_gap_and_missing_engine(self):
        t = self.start + 6*3600
        meter = dict(calls={str(t): [1,1]}, sampled=t, updated=t, since=t, usage={}, gap=0)
        self.m.record_alias(self.db, "a", meter)
        row = self.m.alias_report(self.db, self.ms, t)["sky-fast"]
        self.assertTrue(row["partial"])
        self.assertEqual((row["fresh"], row["ok"]), (1, 1))

    def test_token_cost_and_coverage(self):
        with open(helpers.fixture("gateway", "meter.json")) as f:
            raw = f.read()
        meter = self.m.parse_meter(raw)
        self.assertNotIn("private", json.dumps(meter))
        self.assertIsNone(self.m.parse_meter(raw.replace('"cached":30', '"cached":300')))
        t = meter["updated"]
        start = t - 30*86400 + 600
        prices = {"gpt-6-luna": dict(input=1, cache_read=0.1, output=5, cache_write_5m=0, cache_write_1h=0)}
        result = self.m.meter_report([meter, meter], t, start, prices)
        self.assertEqual(result["rolling30"]["input"], 340)
        self.assertAlmostEqual(result["rolling30"]["usd"], 2*(120+5+450)/1e6)
        self.assertFalse(result["gap"])
        self.assertTrue(self.m.meter_report([meter, None], t, start, prices)["gap"])
        self.assertTrue(self.m.meter_report([dict(meter,calls={})], t, start, prices)["gap"])
        self.assertIsNone(self.m.meter_report([meter], t, start, {})["rolling30"]["usd"])
        cutoff = t - 86400 + 600
        self.assertEqual(self.m.meter_report([meter], t, cutoff, prices)["rolling30"]["input"], 120)
        self.assertEqual(self.m.meter_report([meter], t+30*86400, t+600, prices)["rolling30"]["input"], 0)
