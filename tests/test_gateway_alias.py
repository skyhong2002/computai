"""Check the on-engine join and local daily totals without contacting any engine."""
import json
import unittest
from tests import helpers


class Alias(unittest.TestCase):
    def setUp(self):
        self.m = helpers.load()
        self.db = self.m.open_ledger(":memory:")
        self.addCleanup(self.db.close)
        self.ms = [dict(name=name, gateway_log="log", gateway_alias="bulk") for name in ("a", "b")]
        self.start = self.m.local_ts(2026, 12, 13)

    def test_only_numeric_buckets_from_exclusive_route(self):
        scope = {"__name__": "fixture"}
        exec(self.m.ALIAS_REMOTE, scope)
        with open(helpers.fixture("gateway", "alias.json")) as f:
            config = json.load(f)
        for entry in config["api-key-usage"]["example"].values():
            entry["recent_requests"] = ([{"success": 0, "failed": 0}] * 20 + entry["recent_requests"])[-20:]
        get = lambda endpoint: config if endpoint == "openai-compatibility" else config[endpoint]
        raw = json.dumps(scope["collect"](get, "bulk"))
        self.assertNotIn("fixture-only", raw)
        self.assertEqual(self.m.parse_alias(raw)[1][-2:], [[1, 1], [2, 0]])
        config["openai-compatibility"][0]["models"].append({"alias": "other"})
        with self.assertRaises(ValueError):
            scope["collect"](get, "bulk")

    def test_opt_in_and_reject_bad_data(self):
        for alias in ("", "foo'; exit"):
            self.assertNotIn("api-key-usage", self.m.remote_script([], {"path": "log", "alias": alias}))
        for val in (-1, True, "bad", 2**55):
            self.assertIsNone(self.m.parse_alias(json.dumps([0, [[1, val]] * 20])))
        self.assertIsNone(self.m.parse_alias(None))

    def test_deduplicate_exclude_yesterday_and_mark_stale(self):
        t = self.start + 600
        for name in ("a", "b", "a"):
            self.m.record_alias(self.db, name, "bulk", (t, [[24, 2]] * 18 + [[3, 0], [1, 1]]), t)
        report = lambda ts: self.m.alias_report(self.db, self.ms, ts)["bulk"]
        self.assertEqual(report(t), dict(ok=8, failed=2, fresh=2, engines=2, partial=False))
        self.assertTrue(report(t+301)["partial"])
        self.m.record_alias(self.db, "b", "bulk", (t, [[0, 0]] * 20), t+10)
        self.assertEqual(report(t+10)["ok"], 8)
        self.assertTrue(report(t+10)["partial"])
        self.assertEqual(report(t+86400)["ok"], 0)

    def test_gap_and_missing_engine(self):
        t = self.start + 6*3600
        self.m.record_alias(self.db, "a", "bulk", (t, [[1, 1]] * 20), t)
        row = self.m.alias_report(self.db, self.ms, t)["bulk"]
        self.assertTrue(row["partial"])
        self.assertEqual((row["fresh"], row["ok"]), (1, 20))

    def test_token_cost_and_coverage(self):
        with open(helpers.fixture("gateway", "meter.json")) as f:
            raw = f.read()
        meter = self.m.parse_meter(raw)
        self.assertNotIn("private", json.dumps(meter))
        self.assertIsNone(self.m.parse_meter(raw.replace('"cached":30', '"cached":300')))
        t = self.start + 1200
        meter.update(updated=t, since=self.start+10)
        prices = {"gpt-6-luna": dict(input=1, cache_read=0.1, output=5, cache_write_5m=0, cache_write_1h=0)}
        result = self.m.meter_report([meter, meter], t, 2, prices)
        self.assertEqual(result["today"]["input"], 240)
        self.assertEqual(result["month"]["input"], 340)
        self.assertAlmostEqual(result["today"]["usd"], 2*(90+3+250)/1e6)
        self.assertTrue(result["month_partial"])
        self.assertFalse(result["gap"])
        self.assertTrue(self.m.meter_report([meter, None], t, 1, prices)["gap"])
        self.assertTrue(self.m.meter_report([meter], t, 2, prices)["gap"])
        self.assertIsNone(self.m.meter_report([meter], t, 1, {})["today"]["usd"])
