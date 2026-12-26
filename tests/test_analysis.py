import io
import json
import os
import subprocess
import sys
import unittest

from tests import helpers

PRICES = {"claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_read": 0.2,
                              "cache_write_5m": 5.0, "cache_write_1h": 8.0}}


class CacheReport(unittest.TestCase):
    def setUp(self):
        self.m = helpers.load()
        self.db = self.m.open_ledger(":memory:")
        self.addCleanup(self.db.close)

    def req(self, uid, ts, read, w1h, session="s1", sub=0):
        return dict(source="claude", uid=uid, ts=ts, model="claude-opus-5-5", session=session,
                    project="/p/demo", input=10, cache_read=read, cache_write_1h=w1h, output=100, subagent=sub)

    def test_unidentified_cache_reads_are_not_zero_rewrites(self):
        self.m.add_usage(self.db, [self.req("1", 1000, 900, 0, session="")])
        text = self.m.render_cache(self.m.cache_report(self.db, 0, 2000, PRICES))
        self.assertIn("session IDs", text)
        self.assertNotIn("0 rewrites", text)
        self.assertGreater(self.m.card_ops(self.db, 0, 2000)["cache_hit_pct"], 0)

    def test_daily_report_never_inserts_a_zero_for_tomorrow(self):
        from unittest.mock import patch
        t = self.m.local_ts(2026, 12, 23) + 16 * 3600
        with patch.object(self.m, "now", return_value=t):
            days = self.m.report_data(self.db, self.m.local_ts(2026, 12, 1),
                                      self.m.local_ts(2027, 1, 1), "2026-12")["days"]
        self.assertEqual((len(days), days[-1]["day"]), (23, "2026-12-23"))

    def test_daily_total_adds_the_displayed_cents(self):
        r = self.m.report_data(self.db, *self.m.month_range())
        r["days"] = [dict(day="2026-12-18", claude=4.376, codex=2.446, cloud=0, other=0)]
        page = self.m.render_report_html(r)
        self.assertIn("<td>$4.38</td><td>$2.45</td><td>$6.83</td>", page)
        self.assertIn("Usage at API prices", page)
        self.assertIn("Est. month-end bill", page)
        self.assertEqual(r["days"][0]["claude"], 4.376)
        self.assertIn("before daily rounding", page)
        r["days"][0]["claude"] = 1004.376
        self.assertIn("<td>$1004.38</td><td>$2.45</td><td>$1006.83</td>", self.m.render_report_html(r))

    def test_source_rounding_does_not_change_the_ledger(self):
        r = self.m.report_data(self.db, *self.m.month_range())
        s = r["summary"]
        s["sources"] = [dict(source=k, models=[], cost_usd=v) for k, v in (("claude", 77.664), ("codex", 33.604))]
        s["total_cost_usd"] = 111.268
        page = self.m.render_report_html(r)
        self.assertIn("Rounding difference", page)
        self.assertIn("<strong>$0.01</strong>", page)
        self.assertIn("<b>$111.27</b>", page)
        self.assertEqual(s["total_cost_usd"], 111.268)
        self.assertEqual(self.m.source_rounding(s), 0.01)
        s["sources"][0]["cost_usd"] = 77.666
        s["sources"][1]["cost_usd"] = 33.606
        s["total_cost_usd"] = 111.272
        self.assertEqual(self.m.source_rounding(s), -0.01)
        s["total_cost_usd"] = 111.28
        self.assertNotIn("Rounding difference", self.m.render_report_html(r))

    def test_rewrites_and_waste(self):
        self.m.add_usage(self.db, [
            self.req("1", 1000, 0, 100000),          # 第一筆：寫入快取是正常的
            self.req("2", 1060, 100000, 2000),       # 命中
            self.req("3", 1060 + 4000, 0, 102000),   # 隔了 4000 秒 > 1 小時：過期重寫
            self.req("4", 5100, 102000, 1000),
            self.req("5", 5200, 0, 103000),          # 沒隔多久卻整段重寫：前綴變了
            self.req("6", 5300, 0, 50000, sub=1),    # subagent 不算
            self.req("7", 5300, 0, 50000, session="s2"),   # 別的 session 的第一筆
        ])
        c = self.m.cache_report(self.db, 0, 10000, PRICES)
        self.assertEqual((c["rewrites"], c["expired"]), (2, 1))
        self.assertAlmostEqual(c["wasted_usd"], round((102000 + 103000) * (8.0 - 0.2) / 1e6, 2))
        s = c["sessions"][0]
        self.assertEqual((s["session"], s["requests"], s["rewrites"]), ("s1", 5, 2))
        text = self.m.render_cache(c)
        self.assertIn("2 rewrites (1 after idle expiry)", text)
        self.assertIn("p/demo", text)


if __name__ == "__main__":
    unittest.main()


class Forecast(unittest.TestCase):
    def setUp(self):
        self.sb = helpers.Sandbox()
        os.makedirs(self.sb.config)
        with open(os.path.join(self.sb.config, "config.ini"), "w") as f:
            f.write("[plans]\nclaude = Max, 100, x\ncodex = Plus, 20, x\n\n[budget]\nmonthly_usd = 200\n")
        self.old = dict(os.environ)
        os.environ.update(COMPUTAI_CONFIG_DIR=self.sb.config, TZ="UTC")
        if hasattr(__import__("time"), "tzset"):
            __import__("time").tzset()
        self.m = helpers.load()
        self.db = self.m.open_ledger(":memory:")
        self.addCleanup(self.db.close)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        self.sb.close()

    def test_partial_power_keeps_known_cost_and_discloses_the_gap(self):
        m = self.m
        t = m.calendar_ts(2026, 9, 11)
        for i, watts in enumerate((None, None, 900, 900)):
            self.db.execute("INSERT INTO samples (machine, ts, power_w, ai_active) VALUES ('box', ?, ?, 0)",
                            (t - 180 + 60 * i, watts))
        ps = dict(m.power_settings(), price_per_kwh=0.35)
        f = m.forecast(self.db, t=t, ps=ps)
        self.assertEqual(f["variable_by_source"]["electricity"], 0.01)
        self.assertTrue(f["missing_electricity"])
        self.assertIn("missing electricity costs excluded", " ".join(m.forecast_conclusion(f)))
        self.db.execute("UPDATE samples SET power_w = 0 WHERE power_w IS NULL")
        self.assertFalse(m.forecast(self.db, t=t, ps=ps)["missing_electricity"])

    def test_interrupted_sampling_keeps_both_measured_intervals(self):
        m, t = self.m, self.m.calendar_ts(2026, 9, 11)
        ps = dict(m.power_settings(), price_per_kwh=0.35)
        for age in (1800, 1740, 60, 0):
            self.db.execute("INSERT INTO samples (machine, ts, power_w, ai_active) VALUES ('box', ?, 900, 0)",
                            (t - age,))
        f = m.forecast(self.db, t=t, ps=ps)
        self.assertTrue(f["missing_electricity"])
        self.assertEqual(f["variable_by_source"]["electricity"], 0.01)
        row = m.machine_report(self.db, t - 1800, t + 1, ps)[0]
        self.assertEqual((row["kwh"], row["covered_hours"], row["power_unknown_hours"]), (0.03, 0.03, 0.47))
        self.assertTrue(row["energy_measured"])
        self.db.execute("UPDATE samples SET ts = ts + 1080 WHERE ts < ?", (t - 60,))
        self.assertFalse(m.forecast(self.db, t=t, ps=ps)["missing_electricity"])

    def test_interruption_across_month_only_counts_the_in_month_gap(self):
        m, start = self.m, self.m.calendar_ts(2026, 9, 1)
        for offset in (-1680, 60, 120):
            self.db.execute("INSERT INTO samples (machine, ts, power_w) VALUES ('box', ?, 900)", (start + offset,))
        ps = dict(m.power_settings(), price_per_kwh=0.35)
        row = m.machine_report(self.db, start, start + 121, ps)[0]
        self.assertEqual((row["samples"], row["power_unknown_hours"], row["kwh"]), (2, 0.02, 0.015))
        self.assertTrue(m.forecast(self.db, t=start + 120, ps=ps)["missing_electricity"])
        self.db.execute("DELETE FROM samples WHERE ts < ?", (start,))
        self.assertFalse(m.forecast(self.db, t=start + 120, ps=ps)["missing_electricity"])

    def test_projection(self):
        t = self.m.calendar_ts(2026, 9, 11)            # 9/11 00:00，過了 10 天、還剩 20 天
        self.m.add_usage(self.db, [
            dict(source="cloud", uid="a", ts=self.m.calendar_ts(2026, 9, 2), model="H100", cost_usd=30.0),
            dict(source="cloud", uid="b", ts=self.m.calendar_ts(2026, 9, 8), model="H100", cost_usd=14.0),
            dict(source="claude", uid="c", ts=self.m.calendar_ts(2026, 9, 5), model="claude-opus-5-5",
                 output=1000000),
        ])
        f = self.m.forecast(self.db, t=t)
        self.assertEqual(f["subscriptions_usd"], 120.0)
        self.assertEqual(f["variable_so_far_usd"], 44.0)
        self.assertEqual(f["daily_rate_usd"], 2.0)           # 最近 7 天花了 14
        self.assertEqual(f["projected_usd"], 120 + 44 + 2 * 20)
        self.assertTrue(f["over_budget"])
        self.assertEqual(f["subscription_value_projected"]["claude"], 60.0)   # $20 花了 10 天 -> 30 天 $60
        self.assertIn("! over the $200.00 budget", "\n".join(self.m.forecast_conclusion(f)))
        self.assertIn("$120.00 + spent so far $44.00 + $2.00/day for 20 days = $204.00", self.m.render_forecast(f))


class Plans(unittest.TestCase):
    def setUp(self):
        self.sb = helpers.Sandbox()
        os.makedirs(self.sb.config)
        with open(os.path.join(self.sb.config, "config.ini"), "w") as f:
            f.write("[plans]\nclaude = Max 20x, 200, x\ncodex = Plus, 20, x\n\n"
                    "[plan_options]\nclaude = Pro 20 x1, Max 5x 100 x5, Max 20x 200 x20\n"
                    "codex = Plus 20 x1, Pro 200 x20\n")
        self.old = dict(os.environ)
        os.environ["COMPUTAI_CONFIG_DIR"] = self.sb.config
        self.m = helpers.load()
        self.db = self.m.open_ledger(":memory:")
        self.addCleanup(self.db.close)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        self.sb.close()

    def report(self, sims):
        """結論接算式，跟 --analyze 的順序一樣。"""
        return "\n".join(self.m.plan_conclusions(sims) + [self.m.render_plans(sims)])

    def test_downgrade_and_upgrade(self):
        t = 10 * 86400
        lim = lambda src, ts, pct: dict(source=src, name="week", ts=ts, used_percent=pct, window_minutes=10080)
        self.m.add_limits(self.db, [lim("claude", t - 86400, 12.0), lim("claude", t - 3600, 15.0),
                                    lim("codex", t - 3600, 100.0)])
        sims = {r["source"]: r for r in self.m.simulate_plans(self.db, t=t)}
        c = sims["claude"]
        self.assertEqual(c["peak_percent"], 15.0)
        # 15% 的 20x -> 5x 約 60%、Pro 約 300%
        self.assertEqual(c["recommend"], "Max 5x")
        self.assertEqual([o["projected_peak"] for o in c["options"]], [300.0, 60.0, 15.0])
        self.assertEqual(sims["codex"]["recommend"], "Pro")
        text = self.report(self.m.simulate_plans(self.db, t=t))
        self.assertIn("  claude     CAN DOWNGRADE to Max 5x ($100.00/month), saving $100.00/month", text)
        self.assertIn("peak was only 15% of the week limit; Max 5x would peak around 60%", text)
        self.assertEqual(text.count("2 limit readings over 23h00m, not a full 30 days"), 1)      # 依據寫在結論，算式不重複
        self.assertLess(text.index("CAN DOWNGRADE"), text.index("peak was only"))      # 先講結論，再列算式
        self.assertIn("  codex      UPGRADE to Pro ($200.00/month)", text)
        self.assertIn("you reached 100% of the week limit", text)
        self.assertNotIn("would go over", text)

    def test_every_peak_says_how_many_readings_it_rests_on_until_there_are_30_days(self):
        self.addCleanup(self.m.set_lang, "en")
        t = 40 * 86400
        row = lambda ts, pct: dict(source="claude", name="week", ts=ts, used_percent=pct, window_minutes=10080)
        self.m.add_limits(self.db, [row(t - 5400 + i * 1800, 30.0 + i) for i in range(4)])
        text = lambda: next(x["text"] for x in self.m.insights(self.db, t=t))
        sim = lambda: next(r for r in self.m.simulate_plans(self.db, t=t) if r["source"] == "claude")
        self.assertEqual((sim()["readings"], sim()["reading_seconds"]), (4, 5400))
        self.assertIn("Peak 33% of the weekly limit (4 readings over 1h30m, not a full 30 days)", text())
        self.assertNotIn("30-day peak", text())
        self.assertIn("4 readings over 1h30m, not a full 7 days", self.m.weekly(self.db, t))
        self.m.set_lang("zh")
        self.assertIn("4 筆讀數、跨 1h30m，不滿 30 天", text())
        self.m.set_lang("en")
        self.m.add_limits(self.db, [row(t - 29 * 86400 + i * 3600, 20.0 + i % 3) for i in range(40)])
        self.assertIn("44 readings over 29d0h, not a full 30 days", text())
        self.assertIn("44 limit readings over 29d0h", self.report([sim()]))
        self.m.add_limits(self.db, [row(t - 30 * 86400, 20.0)])
        self.assertIn("30-day peak 33% of the weekly limit", text())
        self.assertNotIn("not a full", text() + self.report([sim()]))
        self.assertEqual([self.m.readings_text(n, sec) for n, sec in ((1, 0), (3, 20), (3, 60))],
                         ["1 reading", "3 readings within a minute", "3 readings over 1m"])
        for days in (30, 7):
            edge = days * 86400 - 6 * 3600
            self.assertEqual([self.m.spans_window(x, days) for x in (edge - 1, edge)], [False, True])

    def test_regular_readings_count_as_a_full_window(self):
        t = 90 * 86400 + 1234
        self.m.add_limits(self.db, [dict(source="claude", name="week", ts=t - i * 2700, used_percent=30.0 + i % 5,
                                         window_minutes=10080) for i in range(60 * 32)])
        self.assertIn("30-day peak 34%", next(x["text"] for x in self.m.insights(self.db, t=t)))
        self.assertNotIn("not a full", self.m.weekly(self.db, t))

    def test_weekly_states_the_short_plan_basis_once(self):
        t = 90 * 86400
        for sources in (("claude",), ("claude", "codex")):
            for src in sources:
                self.m.add_limits(self.db, [dict(source=src, name="week", ts=t - 3000 + i * (600 if src == "claude" else 300) , used_percent=20.0 + i,
                                                 window_minutes=10080) for i in range(5)])
            for lang, words in (("en", "not a full 30 days"), ("zh", "不滿 30 天")):
                self.m.set_lang(lang)
                self.addCleanup(self.m.set_lang, "en")
                text = self.m.weekly(self.db, t)
                if len(sources) == 1:
                    self.assertEqual(text.count(words), 1)
                else:
                    self.assertEqual(text.count(self.m.T("wk_plan_basis")), 1)
                    self.assertNotIn(words + (")" if lang == "en" else "）"), text)
                    self.assertIn("40m", text)          # 各自的跨度還在
                    self.assertIn("20m", text)
        self.m.set_lang("en")

    def test_reports_survive_encodings_without_the_decorative_signs(self):
        sb = helpers.Sandbox()
        self.addCleanup(sb.close)
        for enc in ("ascii", "cp932", "cp437", "cp1251"):
            for flag in ("--analyze", "--weekly", "--report", "--summary"):
                r = subprocess.run([sys.executable, helpers.SCRIPT, flag], stdin=subprocess.DEVNULL, capture_output=True,
                                   env=sb.env(PYTHONIOENCODING=enc, COMPUTAI_LANG="en"), timeout=30)
                self.assertEqual(r.returncode, 0, (enc, flag, r.stderr))
                r.stdout.decode(enc)
        for enc, want in (("ascii", "a | b x 2 \\u8a9e"), ("cp1252", "a \u00b7 b \u00d7 2 \\u8a9e"), ("utf-8", "a \u00b7 b \u00d7 2 \u8a9e")):
            out = io.TextIOWrapper(io.BytesIO(), encoding=enc)
            self.m.tolerate_encoding(out)
            out.write("a \u00b7 b \u00d7 2 \u8a9e")
            out.flush()
            self.assertEqual(out.buffer.getvalue().decode(enc), want)

    def test_margin_is_not_exhaustion(self):
        t = 40 * 86400
        for i, pct in enumerate((22.5, 24, 25, 25.1)):
            self.m.add_limits(self.db, [dict(source="claude", name="week", ts=t+i, used_percent=pct, window_minutes=10080)])
            sim = next(r for r in self.m.simulate_plans(self.db, t=t+i) if r["source"] == "claude")
            for text in (self.report([sim]), self.m.insights(self.db, t=t+i)[0]["text"]):
                self.assertEqual("would go over" in text, pct > 25, text)
                self.assertEqual("at most 10% spare" in text, pct <= 25, text)

    def test_analysis_opens_with_conclusions_then_working_then_limits(self):
        t = 10 * 86400
        os.environ["COMPUTAI_FAKE_NOW"] = str(t)
        self.m.add_limits(self.db, [dict(source="claude", name="week", ts=t, used_percent=45.0,
                                         resets_at=t + 5 * 86400, window_minutes=10080)])
        start, end, label = self.m.month_range()
        report = self.m.report_data(self.db, start, end, label)
        for text in (self.m.render_analysis(report["analysis"]), self.m.render_report_text(report)):
            self.assertTrue(text.split("\n\n")[1].startswith("Conclusions\n  bill       $220.00 expected"), text)
            order = [text.index(x) for x in ("KEEP Max 20x", "Downgrading to Max 5x would go over: about 180% of its weekly limit",
                                             "Based on 1 limit reading, not a full 30 days", "Plan check: how", "20/5 capacity",
                                             "Month-end forecast: how", "Assumptions and data limits")]
            self.assertEqual(order, sorted(order))
            for once in ("KEEP Max 20x", "would go over", "may run out", "Conclusions"):      # 同一個結論不重講
                self.assertEqual(text.count(once), 1, once)
        for key in ("readings", "reading_days", "reason", "recommend", "early"):              # JSON 只加欄位
            self.assertIn(key, report["analysis"]["plans"][0])

    def test_risk_does_not_hide_an_upgrade(self):
        t = 10 * 86400
        self.m.add_limits(self.db, [dict(source="codex", name="week", ts=t, used_percent=95.0,
                                         resets_at=t + 5 * 86400, window_minutes=10080)])
        text = " ".join(x["text"] for x in self.m.insights(self.db, t=t))
        self.assertIn("Codex: Peak 95% of the weekly limit (1 reading, not a full 30 days). On Pro", text)
        self.assertNotIn("keep Plus", text)

    def test_verdict_keeps_the_plan_or_admits_missing_evidence(self):
        t = 10 * 86400
        text = self.report(self.m.simulate_plans(self.db, t=t))
        self.assertEqual(text.count("NOT ENOUGH DATA: no limit readings"), 2)
        self.assertNotIn("Based on", text)
        lim = lambda src, pct: dict(source=src, name="week", ts=t - 3600, used_percent=pct, window_minutes=10080)
        self.m.add_limits(self.db, [lim("claude", 95.0), lim("codex", 50.0)])
        text = self.report(self.m.simulate_plans(self.db, t=t))
        self.assertIn("KEEP Max 20x ($200.00/month): near its limit, but no bigger plan is listed", text)
        self.assertIn("KEEP Plus ($20.00/month)\n", text)
        self.assertIn("Based on 1 limit reading, not a full 30 days", text)
        with open(os.path.join(self.sb.config, "config.ini"), "w") as f:
            f.write("[plans]\ncodex = Custom, 33, x\n\n[plan_options]\nclaude = Pro 20 x1\ncodex = Plus 20 x1\n")
        text = self.report(self.m.simulate_plans(self.db, t=t))
        self.assertIn("NOT ENOUGH DATA: current plan not set", text)
        self.assertIn("NOT ENOUGH DATA: Custom is not listed in [plan_options]", text)

    def test_no_downgrade_while_a_limit_is_running_out_early(self):
        t = 10 * 86400
        early = dict(source="claude", name="week", ts=t, used_percent=20.0, resets_at=t + 6 * 86400, window_minutes=10080)
        self.m.add_limits(self.db, [early])
        sim = [r for r in self.m.simulate_plans(self.db, t=t) if r["source"] == "claude"][0]
        self.assertEqual((sim["recommend"], sim["early"]["window"]), ("Max 5x", "week"))
        text = self.report([sim])
        self.assertIn("KEEP Max 20x ($200.00/month) for now", text)
        self.assertNotIn("CAN DOWNGRADE", text)
        self.assertIn("The weekly limit may run out in 4d0h (reset in 6d0h)", text)

    def test_advice_warns_about_early_depletion_and_explains_capacity(self):
        t = 10 * 86400
        self.m.add_limits(self.db, [dict(source="claude", name="week", ts=t, used_percent=45.0,
                                        resets_at=t + 5 * 86400, window_minutes=10080)])
        analysis = self.report(self.m.simulate_plans(self.db, t=t))
        self.assertIn("KEEP Max 20x ($200.00/month), but slow down\n", analysis)
        self.assertIn("The weekly limit may run out in ", analysis)
        self.assertLess(analysis.index("KEEP"), analysis.index("capacity"))
        self.assertIn("45% × 20/5 capacity = 180%", analysis)
        self.assertIn("target <90%", analysis)
        text = " ".join(x["text"] for x in self.m.insights(self.db, t=t))
        self.assertIn("keep Max 20x, but slow down: the weekly limit may run out early. Max 5x would go over (about 180%).", text)
        self.assertNotIn("fits that peak", text)
        weekly = self.m.weekly(self.db, t)
        self.assertIn("Max 5x would go over", " ".join(weekly.split()))
        for line in weekly.splitlines():
            if line.startswith(("> ", "  ")):
                self.assertLessEqual(self.m.vlen(line), 100)

    def test_api_cheaper(self):
        self.m.add_usage(self.db, [dict(source="claude", uid="1", ts=100, model="claude-opus-5-5", output=100000)])
        c = [r for r in self.m.simulate_plans(self.db, t=200) if r["source"] == "claude"][0]
        self.assertTrue(c["api_cheaper"])
        self.assertIn("no limit data yet", c["reason"])


class Payback(unittest.TestCase):
    def setUp(self):
        self.sb = helpers.Sandbox()
        os.makedirs(self.sb.config)
        self.old = dict(os.environ)
        os.environ["COMPUTAI_CONFIG_DIR"] = self.sb.config
        self.m = helpers.load()
        self.db = self.m.open_ledger(":memory:")
        self.addCleanup(self.db.close)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        self.sb.close()

    def config(self, text):
        with open(os.path.join(self.sb.config, "config.ini"), "w") as f:
            f.write(text)

    def test_flat_price(self):
        self.config("[power]\nprice_per_kwh = 0.2\ncurrency = USD\n")
        r = self.m.payback(self.db, 1000, watts=500, hours_per_day=10, rent_per_hour=0.5)
        self.assertAlmostEqual(r["rent_monthly_usd"], round(0.5 * 10 * 30.44, 2))
        self.assertAlmostEqual(r["electricity_monthly_usd"], round(0.5 * 10 * 30.44 * 0.2, 2))
        self.assertAlmostEqual(r["payback_months"], round(1000 / (0.5 * 10 * 30.44 * 0.8), 1))

    def test_from_cloud_history_in_twd(self):
        self.config("[power]\ntariff = tou\ncurrency = TWD\n\n[general]\nusd_to_local = 32\n")
        self.m.record_cloud(self.db, [dict(provider="vast", id="1", name="a", status="running", billing=True,
                                           gpu="4090", gpu_count=2, usd_per_hour=0.8, gpu_util=90)], 1000)
        r = self.m.payback(self.db, 1600, watts=450, hours_per_day=8, t=2000)
        self.assertEqual(r["rent_per_hour"], 0.4)             # 兩張卡 $0.8/h -> 每張 $0.4
        # 每天 8 小時都排得進離峰：夏月 2.27、非夏月 2.15，一年平均
        avg = (2.27 * 4 + 2.15 * 8) / 12
        self.assertAlmostEqual(r["electricity_monthly_usd"], round(0.45 * 8 * 30.44 * avg / 32, 2))

    def test_never_pays_back(self):
        self.config("[power]\nprice_per_kwh = 5\ncurrency = USD\n")
        r = self.m.payback(self.db, 1000, watts=1000, hours_per_day=24, rent_per_hour=0.1)
        self.assertIsNone(r["payback_months"])
        self.assertIn("never pays back", self.m.render_payback(r))


class PastMonth(unittest.TestCase):
    def test_past_month_uses_its_own_month(self):
        sb = helpers.Sandbox()
        old = dict(os.environ)
        try:
            os.environ.update(COMPUTAI_CONFIG_DIR=sb.config, COMPUTAI_FAKE_NOW="1790900000")   # 10 月
            m = helpers.load()
            db = m.open_ledger(":memory:")
            start, end, label = m.month_range("2026-09")
            a = m.analyze(db, start, end, label)
            self.assertEqual(a["forecast"]["month"], "2026-09")
            self.assertEqual(a["forecast"]["days_left"], 0.0)
            db.execute("INSERT INTO samples (machine, ts, power_w) VALUES ('b', ?, 10)", (start - 60,))
            db.execute("INSERT INTO samples (machine, ts, power_w) VALUES ('b', ?, 10)", (start + 60,))
            self.assertEqual(m.machine_report(db, start, end)[0]["samples"], 1)
            db.close()
        finally:
            os.environ.clear()
            os.environ.update(old)
            sb.close()


class Insights(unittest.TestCase):
    def test_insights_text(self):
        sb = helpers.Sandbox()
        old = dict(os.environ)
        try:
            os.makedirs(sb.config)
            with open(os.path.join(sb.config, "config.ini"), "w") as f:
                f.write("[plans]\nclaude = Max 20x, 200, x\n\n[plan_options]\nclaude = Pro 20 x1, Max 5x 100 x5, Max 20x 200 x20\n")
            os.environ.update(COMPUTAI_CONFIG_DIR=sb.config, COMPUTAI_FAKE_NOW=str(10 * 86400))
            m = helpers.load()
            db = m.open_ledger(":memory:")
            m.add_limits(db, [dict(source="claude", name="week", ts=10 * 86400 - 60, used_percent=15.0,
                                   window_minutes=10080)])
            texts = [x["text"] for x in m.insights(db)]
            self.assertIn("Claude Code: you never used more than 15% of the weekly limit "
                          "(1 reading, not a full 30 days) - Max 5x ($100/month) "
                          "would probably be enough", texts)
            m.set_lang("zh")
            texts = [x["text"] for x in m.insights(db)]
            self.assertIn("Claude Code：每週額度最多只用到 15%（1 筆讀數，不滿 30 天），改用 Max 5x（每月 $100）應該就夠了", texts)
            db.close()
        finally:
            os.environ.clear()
            os.environ.update(old)
            sb.close()


class InsightsNow(unittest.TestCase):
    def test_used_up_only_when_it_is_now(self):
        sb = helpers.Sandbox()
        old = dict(os.environ)
        try:
            os.makedirs(sb.config)
            with open(os.path.join(sb.config, "config.ini"), "w") as f:
                f.write("[plans]\ncodex = Pro, 200, x\n\n[plan_options]\ncodex = Plus 20 x1, Pro 200 x6\n")
            os.environ.update(COMPUTAI_CONFIG_DIR=sb.config, COMPUTAI_FAKE_NOW=str(10 * 86400))
            m = helpers.load()
            db = m.open_ledger(":memory:")
            # 這個月稍早用光過（那個週期已經結束），現在新週期只用了 39%
            m.add_limits(db, [dict(source="codex", name="week", ts=3 * 86400, used_percent=100.0, window_minutes=10080,
                                   resets_at=5 * 86400),
                              dict(source="codex", name="week", ts=10 * 86400 - 60, used_percent=39.0,
                                   window_minutes=10080, resets_at=16 * 86400)])
            texts = " ".join(x["text"] for x in m.insights(db))
            self.assertNotIn("is used up", texts)
            self.assertIn("Peak 100% of the weekly limit (2 readings over 6d23h, not a full 30 days)", texts)
            db.close()
        finally:
            os.environ.clear()
            os.environ.update(old)
            sb.close()


class Recap(unittest.TestCase):
    def test_recap(self):
        sb = helpers.Sandbox()
        old = dict(os.environ)
        try:
            os.makedirs(sb.config)
            with open(os.path.join(sb.config, "config.ini"), "w") as f:
                f.write("[plans]\nclaude = Max, 100, x\n")
            os.environ.update(COMPUTAI_CONFIG_DIR=sb.config, TZ="UTC")
            if hasattr(__import__("time"), "tzset"):
                __import__("time").tzset()
            m = helpers.load()
            db = m.open_ledger(":memory:")
            day = lambda mo, d: m.calendar_ts(2026, mo, d, 12)
            m.add_usage(db, [dict(source="claude", uid=str(i), ts=day(3, 1 + i), model="claude-opus-5-5",
                                  project="/secret/project", output=1000000) for i in range(3)] +
                            [dict(source="claude", uid="x", ts=day(5, 1), model="claude-opus-5-5", output=5000000)])
            r = m.recap(db, 2026)
            self.assertEqual((r["active_days"], r["longest_streak"]), (4, 3))
            self.assertEqual(r["busiest_day"], "2026-05-01")
            self.assertEqual(r["subscription_fees_usd"], 200.0)       # 有用量的 2 個月 × $100
            self.assertEqual(r["value_ratio"], round(160 / 200.0, 1))
            html = m.render_recap_html(r)
            self.assertNotIn("secret", html + m.render_recap(r))     # 拿去分享的，不放專案名稱
            self.assertIn("2026", html)
            db.close()
        finally:
            os.environ.clear()
            os.environ.update(old)
            sb.close()


class Weekly(unittest.TestCase):
    def setUp(self):
        self.sb = helpers.Sandbox()
        self.old = dict(os.environ)
        os.environ.update(COMPUTAI_CONFIG_DIR=self.sb.config, COMPUTAI_FAKE_NOW="1790000000")
        for k in ("DISCORD_WEBHOOK_URL", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
            os.environ.pop(k, None)
        self.m = helpers.load()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        self.sb.close()

    def test_text(self):
        db = self.m.open_ledger(":memory:")
        self.m.add_usage(db, [dict(source="claude", uid="1", ts=1790000000 - 3600, model="claude-opus-5-5",
                                   output=1000000)])
        text = self.m.weekly(db)
        self.assertIn("Claude Code: $20.00", text)
        self.assertEqual(text.splitlines()[2], "- total at API prices: $20.00")      # 先寫總額，明細在後面
        self.assertLess(text.index("total at"), text.index("Claude Code: $20.00"))
        db.close()

    def test_weekly_puts_limits_at_risk_and_advice_before_the_details(self):
        db = self.m.open_ledger(":memory:")
        self.addCleanup(db.close)
        t = 1790000000
        self.m.add_usage(db, [dict(source="codex", uid="1", ts=t - 3600, model="gpt-5.5", output=1000)])
        self.m.add_limits(db, [dict(source="codex", name="week", ts=t, used_percent=64.0, window_minutes=10080,
                                    resets_at=t + 5 * 86400)])
        for name, watts in (("box", 100.0), ("nas", None)):
            db.execute("INSERT INTO samples (machine, ts, power_w) VALUES (?, ?, ?)", (name, t - 60, watts))
        text = self.m.weekly(db)
        order = [text.index(x) for x in ("total at API", "! Codex weekly limit may run out in", "tokens out", "limit peaks: ")]
        self.assertEqual(order, sorted(order))
        self.assertIn("codex week 64% used (1 reading, not a full 7 days)", text)
        self.assertIn("machines: kWh pending (box), Energy unmeasured (nas)", text)

    def test_weekly_window_has_times_and_excludes_outside_readings(self):
        import time
        db = self.m.open_ledger(":memory:")
        self.addCleanup(db.close)
        t = self.m.local_ts(2026, 12, 23) + 16 * 3600
        start = t - 168 * 3600
        self.m.add_usage(db, [dict(source="claude", uid=str(ts), ts=ts, model="demo", cost_usd=1.0)
                              for ts in (start - 1, start, t, t + 1)])
        self.m.add_limits(db, [dict(source="codex", name="week", ts=t + 1, used_percent=94, window_minutes=10080)])
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            text = self.m.weekly(db, t)
            self.assertIn("168", text.splitlines()[0])
            for ts in (start, t):
                self.assertIn(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)), text.splitlines()[0])
            self.assertIn("$2.00", text)
            self.assertNotIn("week 94%", text)

    def test_send(self):
        import urllib.error
        import urllib.request
        sent = []

        class Resp:
            status = 204
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def fake(req, timeout=0):
            sent.append((req.full_url, json.loads(req.data)))
            if "telegram" in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 401, "no", {}, None)
            return Resp()
        orig = urllib.request.urlopen
        urllib.request.urlopen = fake
        try:
            self.assertEqual(self.m.send_report("hi"), [])            # 沒設定就什麼都不送
            os.environ.update(DISCORD_WEBHOOK_URL="https://discord.example/hook/SECRET1",
                              TELEGRAM_BOT_TOKEN="SECRET2", TELEGRAM_CHAT_ID="42")
            res = self.m.send_report("hello")
        finally:
            urllib.request.urlopen = orig
        self.assertEqual(res, [("discord", True, "HTTP 204"), ("telegram", False, "HTTP 401")])
        self.assertEqual(sent[0][1], {"content": "hello"})
        self.assertEqual(sent[1][1], {"chat_id": "42", "text": "hello"})
        self.assertNotIn("SECRET", json.dumps(res))
