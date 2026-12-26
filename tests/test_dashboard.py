import os
import re
import unittest

from tests import helpers


class Dashboard(unittest.TestCase):
    def setUp(self):
        self.sb = helpers.Sandbox()
        self.old = dict(os.environ)
        os.environ.update(COMPUTAI_CONFIG_DIR=self.sb.config, COMPUTAI_DATA_DIR=self.sb.data,
                          COMPUTAI_FIXTURES=helpers.fixture("machines"), COMPUTAI_FAKE_NOW="1790000000")
        os.makedirs(self.sb.config)
        with open(os.path.join(self.sb.config, "config.ini"), "w") as f:
            f.write("[machines]\nmac = mac\n\n[machine.mac]\nservices = ollama:11434\nidle_watts = 6\n"
                    "max_watts = 30\n\n[power]\nidle_alert_minutes = 0\n")
        self.m = helpers.load()
        self.db = self.m.open_ledger()
        self.addCleanup(self.db.close)
        self.m.add_usage(self.db, [dict(source="claude", uid="1", ts=1789999000, model="claude-opus-5-5",
                                        project="/p/x", output=1000000)])
        self.m.add_limits(self.db, [dict(source="codex", name="week", ts=1789999000, used_percent=97.0,
                                         window_minutes=10080, resets_at=1790003600)])
        self.m.sample_machines(self.db)
        self.st = self.m.dashboard_state(self.db)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        self.sb.close()

    def test_state(self):
        st = self.st
        self.assertEqual(st["sources"][0]["source"], "claude")
        self.assertEqual(st["machines"][0]["machine"], "mac")
        self.assertEqual(st["machines"][0]["loaded"][0]["name"], "qwen3:0.6b")
        self.assertTrue(any(a["kind"] == "idle_model" for a in st["alerts"]))
        self.assertIn("Codex week 3% left (1h00m)", st["line_text"])
        self.assertEqual(st["verdict"]["level"], "warn")              # 97% 和閒置的模型：注意
        self.assertEqual(st["verdict"]["items"][0][0], "warn")

    def test_ascii_stale_sample_retains_hardware_without_live_estimates(self):
        m = self.m
        m.set_lang("en")
        m.set_style(ascii_=True, theme="classic")
        machine = m.latest_samples(self.db, 1790000400)[0]
        compact = m.machine_compact(machine, 72)
        detail = "\n".join(m.machine_panel(machine, 112))
        for text in (compact, detail):
            text.encode("ascii")
            self.assertIn("stale", text)
            self.assertIn("Apple M3", text)
            self.assertNotIn("no GPU", text)
        self.assertNotIn("0 W", detail)
        self.assertNotIn("free:", detail)

    def test_short_screen_flags_old_limit_and_keeps_plan_cost_without_activity(self):
        self.m.set_lang("en")
        self.st["limits"][0].update(age=25200, used_percent=20)
        page = self.m.render_live(self.st, 80, height=23, theme_name="cyber", view="overview")
        self.assertIn("seen 7h00m ago", page)
        st = dict(self.st, ledger_empty=True, sources=[], machines=[], limits=[], alerts=[], devices=[],
                  forecast={"projected_usd": 100.0})
        page = self.m.render_live(st, 80, height=23, theme_name="cyber", view="overview")
        self.assertNotIn("ALL CLEAR", page)
        self.assertIn("Waiting for usage or machine data", page)
        self.assertIn("$100.00", page)
        self.assertIn("--doctor", page)

    def test_narrow_second_quota_shows_its_own_age(self):
        self.m.set_lang("en")
        old = dict(self.st["limits"][0], source="claude", age=7 * 3600, used_percent=70)
        self.st["limits"].append(old)
        for height in (23, 38):
            page = self.m.render_live(self.st, 72, height=height, theme_name="cyber", view="overview")
            self.assertIn("seen 7h00m ago", page)

    def quotas(self):
        base = dict(self.st["limits"][0], age=60, used_percent=40, resets_in=7200, elapsed_pct=57.0,
                    eta_full=None, projected_pct=70)
        return [dict(base, source=s, name=n) for s in ("codex", "claude") for n in ("week", "5h")]

    def test_60_columns_keep_old_age_percent_and_reset_of_every_quota(self):
        limits = self.quotas()
        for r in limits[1:]:
            r.update(age=100 * 86400, used_percent=0)
        for lang, words in (("en", ("100% left", "seen 100d0h ago", "2h00m")), ("zh", ("剩 100%", "100d0h 前看到的", "2h00m"))):
            self.m.set_lang(lang)
            for view, height in (("overview", 23), ("overview", 60), ("limits", 23), ("limits", 70)):
                page = self.m.render_live(dict(self.st, limits=limits), 60, height=height, theme_name="cyber", view=view)
                self.assertTrue(all(self.m.vlen(ln) <= 60 for ln in page.splitlines()), (lang, view, height))
                self.assertGreaterEqual(page.count(words[1]), 3, (lang, view, height))
                self.assertGreaterEqual(page.count(words[2]), 4, (lang, view, height))
                if height == 23:
                    self.assertGreaterEqual(page.count(words[0]), 3, (lang, view, height))
        self.m.set_lang("en")

    def test_limits_tab_shows_whole_cards_or_one_table_never_both(self):
        self.m.set_lang("en")
        st = dict(self.st, limits=self.quotas())
        for width, height, cards in ((72, 23, False), (72, 38, False), (72, 70, True), (112, 37, True), (112, 23, True), (112, 22, False)):
            page = self.m.render_live(st, width, height=height, theme_name="cyber", view="limits")
            self.assertEqual(page.count("QUOTA LEFT"), 4 if cards else 0, (width, height))
            self.assertEqual("\u2500 LIMITS " in page, not cards, (width, height))
            self.assertLessEqual(len(page.splitlines()), height)
            self.assertEqual(page.count("TIME LEFT" if cards else "\u2503 43% time left"), 4)
            self.assertNotIn("Marker =", page)
            self.assertEqual(page.count("Shorter bar"), 0 if cards else 1)     # 刻線的意思只講一次；卡片上沒有刻線就不提
            visible, _ = self.m.live_viewport(page, width, height + 1)
            self.assertIn("[2 LIMITS]", visible)

    def test_quota_table_handles_missing_reset_and_marks_the_forecast_source(self):
        self.m.set_lang("en")
        self.m.set_style(color=False, theme="cyber")
        row = self.quotas()[0]
        unknown = dict(row, resets_in=None, elapsed_pct=None, projected_pct=None)
        limits = [unknown, dict(row, pace_basis="recent"), dict(row, pace_basis="cycle")]
        table = "\n".join(self.m.quota_panel(dict(self.st, limits=limits), 72, detail=True))
        self.assertIn("Recent ", table)
        self.assertIn("Cycle avg", table)
        self.assertEqual(table.count("at reset"), 2)

    def card(self, width=51, **change):
        self.m.set_style(color=False, theme="cyber")
        return self.m.limit_station(dict(self.quotas()[0], **change), width)

    def test_limit_card_compares_balance_with_time_on_the_same_scale(self):
        self.m.set_lang("en")
        for width in (51, 56, 68, 108):
            lines = self.card(width, pace_basis="recent")          # 用了 40%，時間過了 57%
            self.assertTrue(all(self.m.vlen(ln) <= width for ln in lines))
            quota = next(ln for ln in lines if ln.startswith("QUOTA LEFT"))
            clock = next(ln for ln in lines if ln.startswith("TIME LEFT"))
            self.assertTrue(quota.endswith(" 60%") and clock.endswith(" 43%"))
            cells = lambda ln: sum(ln.count(c) for c in "\u2501\u2504")
            self.assertEqual(cells(quota), cells(clock))
            self.assertGreater(quota.count("\u2501"), clock.count("\u2501"))
            text = "\n".join(lines)
            self.assertIn("So far 40% used in 57% of the time", text)
            self.assertIn("~30% left at reset", text)
            self.assertIn("if last hour's pace holds", text)
        self.assertIn("if cycle average holds", "\n".join(self.card(pace_basis="cycle")))
        self.m._limit_view = "used"
        text = "\n".join(self.card())
        self.assertRegex(text, r"QUOTA USED .* 40%")
        self.assertRegex(text, r"TIME USED .* 57%")
        self.assertIn("So far 40% used in 57% of the time", text)

    def test_early_forecast_and_even_cycle_use_explain_each_other(self):
        self.addCleanup(self.m.set_lang, "en")
        row = dict(self.quotas()[0], used_percent=42.0, elapsed_pct=43.0, resets_in=4 * 86400, eta_full=2 * 86400,
                   projected_pct=158, pace_basis="recent")
        for lang, words in (("en", ("RUNS OUT EARLY", "May run out in 2d0h", "if last hour's pace holds",
                                    "So far 42% used in 43% of the time \u00b7 faster lately")),
                            ("zh", ("會提早用完", "預計 2d0h 後用完", "若維持近一小時的速度",
                                    "目前為止：時間過 43%，額度用 42% \u00b7 近期較快"))):
            self.m.set_lang(lang)
            for width in (60, 72, 112):
                page = self.m.render_live(dict(self.st, limits=[row]), width, height=70, theme_name="cyber", view="limits")
                for word in words:
                    self.assertIn(word, page, (lang, width))
        self.m.set_lang("en")
        for change in (dict(pace_basis="cycle"), dict(projected_pct=60, eta_full=None), dict(projected_pct=None)):
            self.assertNotIn("faster lately", "\n".join(self.card(**dict(row, **change))), change)
        table = "\n".join(self.m.quota_panel(dict(self.st, limits=[row]), 72, detail=True))
        self.assertNotIn("too fast", table)

    def test_limit_table_has_one_legend_that_is_never_cut(self):
        self.addCleanup(self.m.set_lang, "en")
        self.addCleanup(setattr, self.m, "_limit_view", "left")
        squash = lambda x: re.sub(r"[\s\u2502|\u2503]", "", x)
        self.m.set_style(color=False, theme="cyber")
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            for view, suffix in (("left", ""), ("used", "_used")):
                self.m._limit_view = view
                for basis, detail, key in (("recent", True, "q_key"), ("cycle", True, "q_foot"), ("recent", False, "q_foot")):
                    st = dict(self.st, limits=[dict(self.quotas()[0], pace_basis=basis)])
                    for width in (60, 72, 112):
                        lines = self.m.quota_panel(st, width, detail=detail)
                        text = squash("".join(lines))
                        self.assertEqual(text.count(squash(self.m.T(key + suffix))), 1, (lang, view, basis, width))
                        other = "q_foot" if key == "q_key" else "q_key"
                        self.assertNotIn(squash(self.m.T(other + suffix)), text)
                        self.assertTrue(all(self.m.vlen(ln) <= width for ln in lines))

    def test_early_limits_use_the_warning_colour_on_every_view(self):
        self.addCleanup(self.m.set_style)
        self.m.set_lang("en")
        base = dict(self.quotas()[0], used_percent=42.0, resets_in=4 * 86400, pace_basis="recent")
        amber = "38;2;251;191;36m"
        for change, warn in ((dict(eta_full=2 * 86400), True), (dict(), False)):
            st = dict(self.st, limits=[dict(base, **change)], alerts=[])
            for view, width, height in (("overview", 72, 23), ("limits", 60, 13), ("limits", 72, 13)):
                page = self.m.render_live(st, width, color=True, height=height, theme_name="cyber", view=view)
                line = next(ln for ln in page.splitlines() if "58% left" in ln)
                self.assertEqual(amber + "58% left" in line, warn, (view, width))
                gauge = line.split("58% left")[0]              # 量表和數字同一個顏色，沒走的部分還是灰
                self.assertEqual("251;191;36m" in gauge, warn, (view, width))
            for width in (60, 72, 112):
                for theme, view in (("cyber", "overview"), ("cyber", "limits"), ("cyber", None), ("classic", None)):
                    page = self.m.render_live(st, width, color=True, height=70, theme_name=theme, view=view)
                    bar = r"(?:38|48);2;%d;%d;%dm[ \u2501\u2503]" % self.m.AMBER         # 量表的格子，不是文字
                    self.assertEqual(bool(re.search(bar, page)), warn, (theme, view, width))
            self.m.set_style(color=True, theme="cyber")
            for rows in (self.m.limit_station(st["limits"][0], 51), self.m.limit_hero(st["limits"][0], 52)):
                self.assertEqual(amber in rows[1].split("Reset")[0].split("\u2503")[0].split("\u25b2")[0], warn)

    def test_limit_tone_matches_the_web_page(self):
        row = dict(self.quotas()[0], resets_in=4 * 86400)
        for change, tone in ((dict(used_percent=42.0), "brand"), (dict(used_percent=42.0, eta_full=3600), "warn"),
                             (dict(used_percent=85.0), "warn"), (dict(used_percent=100.0, eta_full=0), "fail"),
                             (dict(used_percent=100.0, age=7 * 3600), "brand"),             # 舊讀數不上色，另外寫多久前看到的
                             (dict(used_percent=42.0, eta_full=3600, age=7 * 3600), "brand")):
            self.assertEqual(self.m.limit_tone(dict(row, **change)), tone, change)
        self.m.set_style(color=True, theme="cyber")
        self.addCleanup(self.m.set_style)
        self.addCleanup(setattr, self.m, "_limit_view", "left")
        self.m._limit_view = "used"
        self.assertIn("48;2;%d;%d;%dm" % self.m.RED, self.m.limit_gauge(dict(row, used_percent=100.0, eta_full=0), 20))

    def test_classic_borders_show_the_worst_state_not_the_load(self):
        self.addCleanup(self.m.set_style)
        self.m.set_lang("en")
        busy = dict(self.st["machines"][0], cpu_pct=99.0, gpu_util=99.0, ai_active=True, age=0, stale=False)
        calm = dict(self.quotas()[0], used_percent=42.0, resets_in=4 * 86400)
        early = dict(calm, eta_full=3600)

        def border(title, height=None, **change):
            st = dict(self.st, **dict(dict(machines=[busy], alerts=[], limits=[calm]), **change))
            page = self.m.render_live(st, 112, color=True, height=height, theme_name="classic")
            line = next(ln for ln in page.splitlines() if title in ln and "\u256d" in ln)
            rgb = tuple(int(x) for x in re.match(r"\033\[38;2;(\d+);(\d+);(\d+)m\u256d", line).groups())
            return {self.m.GREEN: "ok", self.m.AMBER: "warn", self.m.RED: "fail"}.get(rgb, rgb)
        idle = dict(kind="idle_model", machine=busy["machine"], message="idle")
        down = dict(kind="machine_unreachable", machine="nas", message="nas: timeout")
        over = dict(self.st["forecast"], over_budget=True, budget_usd=1.0, projected_usd=2.0)
        green = border("LIMITS")
        self.assertNotIn(green, ("warn", "fail"))
        for title in (busy["machine"], "ALERTS", "AI SUBSCRIPTIONS"):
            self.assertEqual(border(title), green, title)                              # 忙碌不是警報
        self.assertEqual(border("MACHINES", height=12), green)
        self.assertEqual(border("LIMITS", limits=[calm, early]), "warn")
        self.assertEqual(border("LIMITS", limits=[early, dict(calm, used_percent=100.0, eta_full=0)]), "fail")
        self.assertEqual(border("ALERTS", limits=[early]), "warn")
        self.assertEqual(border("ALERTS", alerts=[idle, down]), "fail")
        self.assertEqual(border(busy["machine"], alerts=[idle]), "warn")
        self.assertEqual(border(busy["machine"], machines=[dict(busy, age=7200, stale=True)]), "warn")
        self.assertEqual(border("MACHINES", height=12, alerts=[idle]), "warn")
        self.assertEqual(border("MACHINES", height=12, alerts=[idle, down]), "fail")
        self.assertEqual(border("AI SUBSCRIPTIONS", forecast=over), "fail")

    def test_overview_uses_local_alert_times_and_flags_compact_partial_usage(self):
        import time
        r = dict(self.quotas()[0], used_percent=42, eta_full=7200, resets_in=36000)
        st = dict(self.st, limits=[r], alerts=[], devices=[dict(stale=True, error="")])
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            for width in (60, 72):
                page = self.m.render_live(st, width, height=24, theme_name="cyber", view="overview")
                self.assertIn(self.m.T("w_partial"), page)
            wide = self.m.render_live(st, 112, height=38, theme_name="cyber", view="overview")
            for sec in (7200, 36000):
                self.assertIn(time.strftime("%m-%d %H:%M", time.localtime(st["time"] + sec)), wide)

    def test_narrow_overview_lists_only_what_the_status_line_does_not_say(self):
        self.addCleanup(self.m.set_lang, "en")
        a = dict(self.quotas()[0], used_percent=60.0, resets_in=4 * 86400, eta_full=3600)
        b = dict(a, source="claude", eta_full=7200)
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            for width in (60, 72, 90):
                for limits in ([a], [a, b]):
                    st = dict(self.st, limits=limits, alerts=[], insights=[])
                    page = self.m.render_live(st, width, height=30, theme_name="cyber", view="overview")
                    flat = re.sub(r"[\s\u2502]", "", page)
                    for _lv, message in self.m.verdict(st)["items"]:
                        self.assertEqual(flat.count(re.sub(r"\s", "", message)), 1, (lang, width, message))
                    self.assertEqual(self.m.T("h_also") in page, len(limits) > 1)
            tips = dict(self.st, limits=[a], alerts=[], insights=[{"kind": "plan", "text": "EXAMPLE"}])
            self.assertIn("EXAMPLE", self.m.render_live(tips, 72, height=30, theme_name="cyber", view="overview"))

    def test_chinese_punctuation_stays_with_its_words_when_lines_wrap(self):
        text = "每週額度最高用到 64.5%（12 筆讀數、跨 50m，不滿 30 天）。照目前速度 11h50m 後用完（3d0h 後才重置）。"
        for width in range(12, 80):
            lines = self.m.wrap(text, width)
            self.assertEqual("".join(lines).replace(" ", ""), text.replace(" ", ""), width)
            self.assertTrue(all(self.m.vlen(ln) <= width for ln in lines), width)
            self.assertFalse(any(ln[0] in "，。、；：）」" or ln[-1] in "（「" for ln in lines), (width, lines))

    def test_limit_card_states(self):
        self.m.set_lang("en")
        row = self.quotas()[0]
        early = "\n".join(self.card(eta_full=600))
        self.assertIn("May run out in 10m", early)
        self.assertNotIn("at reset", early)
        old = "\n".join(self.card(eta_full=600, age=7 * 3600, pace_basis="recent"))
        self.assertIn("seen 7h00m ago", old)
        for word in ("May run out", "So far", "pace holds", "average holds"):       # 舊讀數不拿來推估
            self.assertNotIn(word, old)
        full = "\n".join(self.card(used_percent=100, eta_full=0))
        self.assertEqual(full.count("2h00m"), 1)
        self.assertNotIn("So far", full)
        bare = "\n".join(self.card(resets_in=None, elapsed_pct=None, projected_pct=None))
        self.assertIn("QUOTA LEFT", bare)
        self.assertNotIn("TIME LEFT", bare)
        self.assertNotIn("Reset", bare)
        for change, word in ((dict(eta_full=600), "RUNS OUT EARLY"), (dict(age=7 * 3600, eta_full=600), "stale"),
                             (dict(used_percent=100), "used up"), (dict(used_percent=85), "nearly used up"),
                             ({}, "on pace"), (dict(projected_pct=None), "")):
            self.assertEqual(self.m.limit_state(dict(row, **change)), word, change)

    def test_limit_cards_fit_in_both_languages_with_an_unlinked_source(self):
        st = dict(self.st, limits=self.quotas()[:2], sources=[dict(source="claude", tokens=1, cost_usd=1)])
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            for width in (60, 72, 112, 160):
                lines = self.m.render_limits_hud(st, width)
                self.assertTrue(all(self.m.vlen(ln) <= width for ln in lines), (lang, width))
                self.assertIn(self.m.T("m_unlinked"), "\n".join(lines))
        self.m.set_lang("en")

    def test_machine_dials_are_whole_or_absent(self):
        self.m.set_lang("en")
        for width in (60, 71, 72, 112):
            page = self.m.render_live(self.st, width, height=90, theme_name="cyber", view="machines")
            self.assertEqual("WATT" in page, width >= 71, width)       # 四個讀數各佔 16 欄，功耗沒有上限刻度
            self.assertTrue(all(self.m.vlen(ln) <= width for ln in page.splitlines()))

    def test_ascii_attention_does_not_claim_all_clear_over_a_limit_warning(self):
        self.m.set_lang("en")
        st = dict(self.st, alerts=[], limits=[dict(self.quotas()[0], eta_full=600)])
        page = self.m.render_live(st, 112, height=60, ascii_=True, theme_name="cyber", view="overview")
        self.assertNotIn("all clear", page)
        self.assertIn("! Codex weekly limit may run out in 10m", page)

    def test_power_readout_has_no_arbitrary_ceiling(self):
        for value in (0, 450, 900, 12000):
            lines = self.m.machine_gauges(dict(cpu_pct=None, gpu_util=None, mem_total=None, power_w=value))
            self.assertIn("WATT", lines[-1])
            self.assertFalse(any("\u2801" <= ch <= "\u28ff" for ch in "".join(lines)))

    def test_missing_sensors_do_not_produce_zero_dials(self):
        self.assertEqual(self.m.machine_gauges(dict(cpu_pct=None, gpu_util=None, gpus=[{}],
                                                    mem_total=None, power_w=None)), [])

    def test_dials_are_dropped_when_they_do_not_fit(self):
        self.m.set_lang("en")
        for view, mark in (("machines", "WATT"), ("local", "SPEED NOW")):
            self.assertNotIn(mark, self.m.render_live(self.st, 72, height=14, theme_name="cyber", view=view))
            self.assertIn(mark, self.m.render_live(self.st, 72, height=90, theme_name="cyber", view=view))

    def test_local_speed_is_a_number_and_bars_are_shares_of_the_month(self):
        row = dict(machine="gpubox", busy=True, stale=False, tok_s=333.3, today_tokens=1, month_tokens=750000, model="big")
        rows = [row, dict(row, model="small", busy=False, tok_s=0.0, month_tokens=250000)]
        lo = dict(rows=rows, today_tokens=2, month_tokens=1000000, api_usd=0.2, power_usd=None, compare="cloud")
        self.m.set_style(color=False, theme="cyber")
        self.addCleanup(self.m.set_lang, "en")
        for lang, words in (("en", ("average over the last minute", "1 of 2 models generating", "SHARE OF THIS MONTH")),
                            ("zh", ("最近一分鐘平均", "1/2 個模型推論中", "各模型佔本月本地 token"))):
            self.m.set_lang(lang)
            for width in range(60, 151):
                lines = self.m.local_gauges({"local": lo}, width)
                self.assertTrue(lines and all(self.m.vlen(ln) == width for ln in lines), (lang, width))
                text = "\n".join(lines)
                self.assertIn("tok/s", text)
                self.assertFalse(any("\u2801" <= ch <= "\u28ff" for ch in text.replace(self.m.spinner(), "")))   # 沒有錶盤
                for word in words[:2]:
                    self.assertIn(word, text)
                self.assertEqual(words[2] in text, "75%" in text and "25%" in text)
                if width >= 112:
                    self.assertIn(words[2], text)
            self.assertIn(words[2], text)
        old = dict(lo, rows=[dict(r, stale=True, busy=False, tok_s=0.0) for r in rows])
        self.m.set_lang("en")
        text = "\n".join(self.m.local_gauges({"local": old}, 112))
        self.assertNotIn("tok/s", text)                    # 太久沒取樣：不知道，不是 0
        self.assertIn("stale", text)

    def mixed(self, **change):
        """一個數得到、一個數不到、一個數得到而且真的是 0 的模型。"""
        row = dict(machine="gpubox", busy=False, stale=False, tok_s=0.0, api_usd=0.0, today_tokens=0, month_tokens=0,
                   today_measured=True, month_measured=True)
        rows = [dict(row, model="counted", today_tokens=120000, month_tokens=750000, api_usd=0.2, busy=True, tok_s=333.0),
                dict(row, model="blind", today_measured=False, month_measured=False), dict(row, model="zero")]
        return dict(dict(rows=rows, today_tokens=120000, month_tokens=750000, api_usd=0.2, power_usd=None, compare="cloud"), **change)

    def test_uncounted_model_is_a_dash_and_a_real_zero_is_zero(self):
        self.addCleanup(self.m.set_lang, "en")
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            for ascii_, dash in ((False, "\u2014"), (True, "-")):
                self.m.set_style(color=False, ascii_=ascii_, theme="cyber")
                for width in range(60, 151):
                    lines = self.m.local_panel(dict(self.st, local=self.mixed()), width)
                    self.assertTrue(all(self.m.vlen(ln) == width for ln in lines), (lang, ascii_, width))
                    row = lambda name: next(ln for ln in lines if " " + name + " " in ln).strip("\u2502| ").split()
                    self.assertEqual(row("blind")[-3:], ["-", dash, dash], (lang, ascii_, width))
                    self.assertEqual(row("zero")[-3:], ["-", "0", "0"], (lang, ascii_, width))
                    flat = re.sub(r"[\s\u2502|]", "", "".join(lines))
                    self.assertIn(re.sub(r"\s", "", self.m.T("l_gap") % dash), flat, (lang, ascii_, width))
                    if ascii_ and lang == "en":
                        "".join(lines).encode("ascii")
            self.m.set_style(color=False, theme="cyber")
            for width in range(60, 151):       # 上面的讀數：數不到的沒有 0%，真的 0 才有
                lines = self.m.local_gauges({"local": self.mixed()}, width)
                self.assertTrue(lines and all(self.m.vlen(ln) == width for ln in lines), (lang, width))
                self.assertIn(self.m.T("l_counted_only"), "\n".join(lines))
                for name, want in (("blind", self.m.T("l_uncounted")), ("zero", "0%")):
                    for ln in (x for x in lines if name in x):
                        self.assertIn(want, ln)
                        self.assertEqual("%" in ln, name == "zero")
            self.assertIn("blind", "\n".join(lines))
            whole = self.mixed(rows=[r for r in self.mixed()["rows"] if r["model"] != "blind"])
            for page in (self.m.local_gauges({"local": whole}, 150), self.m.local_panel(dict(self.st, local=whole), 112)):
                self.assertFalse(any(self.m.T(k).replace("%s ", "") in "\n".join(page) for k in ("l_counted_only", "l_gap")))

    def test_nothing_counted_never_looks_like_zero(self):
        self.addCleanup(self.m.set_lang, "en")
        blind = [r for r in self.mixed()["rows"] if r["model"] == "blind"]
        lo = self.mixed(rows=blind, today_tokens=0, month_tokens=0, api_usd=0)
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            top = "\n".join(self.m.local_gauges({"local": lo}, 112))
            self.assertNotRegex(top, r"tok/s|\$|%|\u2588")            # 速度、token、金額、比例都不畫
            self.assertEqual(top.count(self.m.T("l_uncounted")), 2)
            for width in (100, 112, 160):
                page = self.m.render_live(dict(self.st, local=lo), width, height=40, theme_name="cyber", view="overview")
                self.assertIn(self.m.T("m_today") + " " + self.m.T("l_uncounted"), page)
                self.assertNotIn("tok/s", page)
                page = self.m.render_live(dict(self.st, local=self.mixed()), width, height=40, theme_name="cyber", view="overview")
                self.assertIn("120k " + self.m.T("l_counted") + " ", page)       # 有模型數不到：說明這是已計量的

    def test_measured_flags_follow_each_period_and_working_counters(self):
        now, day = 1790000000, 86400
        svc = lambda kind, model, counters: {"kind": kind, "port": 1, "running": 0, "counters": counters,
                                             "models": [{"name": model, "vram_mb": None}]}
        count = lambda n: {"Q": {"prompt": n, "generation": n}}
        use = lambda ts, model="Q", n=5: dict(source="local", uid="%s%d" % (model, ts), ts=ts, model=model,
                                              project="box", session="proxy", output=n)
        def flags(samples=(), usage=(), t=now):
            db = self.m.open_ledger(":memory:")
            self.addCleanup(db.close)
            for ts, services in samples:
                self.m.record_sample(db, {"name": "box"}, {"cpu": None, "gpus": [], "services": services}, ts)
            self.m.add_usage(db, list(usage))
            rows = self.m.local_overview(db, self.m.latest_samples(db, t), [], t)["rows"]
            self.assertTrue(all(type(r[k]) is bool for r in rows for k in ("today_measured", "month_measured")))
            return {r["model"].lower(): (r["today_measured"], r["month_measured"], r["today_tokens"], r["month_tokens"]) for r in rows}
        ollama = [svc("ollama", "q", {})]
        both = lambda n: [svc("vllm", "Q", count(n))]
        self.assertEqual(flags([(now - 60, ollama), (now, ollama)]), {"q": (False, False, 0, 0)})      # 沒接 proxy
        self.assertEqual(flags([(now - 60, both(7)), (now, both(7))]), {"q": (True, True, 0, 0)})       # 計數器沒動：真的 0
        self.assertEqual(flags([(now, both(7))]), {"q": (False, False, 0, 0)})                           # 第一次讀數還沒有差值
        self.assertEqual(flags([(now - 60, ollama), (now, both(7))]), {"q": (False, False, 0, 0)})
        self.assertEqual(flags([(now - 60, both(7)), (now, ollama)]), {"q": (False, False, 0, 0)})       # 計數器不見了
        self.assertEqual(flags([(now - 960, both(7)), (now - 900, both(7))]), {"q": (False, False, 0, 0)})   # 過期
        self.assertEqual(flags([(now - 960, both(7)), (now - 900, both(9))]), {"q": (True, True, 4, 4)})     # 過期但有紀錄
        self.assertEqual(flags([(now - 60, ollama), (now, ollama)], [use(now - 9 * day)]), {"q": (False, True, 0, 5)})
        self.assertEqual(flags([(now - 60, ollama), (now, ollama)], [use(now - 9 * day), use(now - 5)]), {"q": (True, True, 5, 10)})
        self.assertEqual(flags([(now - 60, ollama), (now, ollama)], [use(now - 5, n=0)]), {"q": (True, True, 0, 0)})
        self.assertEqual(flags([(now - 60, both(7)), (now, both(7))], [use(now - 9 * day)]), {"q": (True, True, 0, 5)})
        midnight = self.m.today_range()[0]                # 剛過午夜：最新一次取樣還是昨天的，今天還不知道
        self.assertEqual(flags([(midnight - 120, both(7)), (midnight - 60, both(7))], t=midnight + 30), {"q": (False, True, 0, 0)})

    def test_ollama_default_tag_matches_proxy_without_borrowing_other_models(self):
        m, now = self.m, 1790000000
        db = m.open_ledger(":memory:")
        self.addCleanup(db.close)
        svc = lambda kind, model: dict(kind=kind, port=1, running=0, counters={}, models=[dict(name=model)])
        def check(*services):
            m.record_sample(db, {"name": "box"}, dict(services=services), now)
            machines = m.latest_samples(db, now)
            rows = m.local_overview(db, machines, [], now)["rows"]
            return [(s["requests"], s["tok_s"]) for s in machines[0]["services"]], {r["model"]: r for r in rows}
        def use(model, tokens):
            m.add_usage(db, [dict(source="local", uid=model, project="box", session="proxy",
                                  ts=now - 5, model=model, output=tokens)])
        use("tiny", 120)
        ollama = svc("ollama", "tiny:latest")
        rates, rows = check(ollama)
        self.assertEqual(rates, [(1, 2.0)])
        self.assertEqual(list(rows), ["tiny:latest"])
        self.assertTrue(rows["tiny:latest"]["today_measured"])
        use("tiny:latest", 60)
        use("tiny:7b", 30)
        rates, rows = check(ollama)
        self.assertEqual(rates, [(2, 3.0)])
        self.assertEqual({k: r["month_tokens"] for k, r in rows.items()}, {"tiny:latest": 180, "tiny:7b": 30})
        rates, rows = check(ollama, svc("vllm", "tiny"))
        self.assertEqual(rates, [(1, 1.0), (1, 2.0)])
        self.assertEqual(rows["tiny"]["today_tokens"], 120)
        self.assertEqual(rows["tiny:latest"]["today_tokens"], 60)

    def test_busy_service_without_model_output_is_not_idle(self):
        m, now = self.m, 1790000000
        db = m.open_ledger(":memory:")
        self.addCleanup(db.close)
        svc = dict(kind="vllm", port=8000, running=1, counters={}, models=[dict(name=x) for x in ("a", "b")])
        m.record_sample(db, {"name": "box"}, dict(services=[svc]), now)
        for age in (0, m.SAMPLE_STALE + 1):
            machines = m.latest_samples(db, now + age)
            local = m.local_overview(db, machines, [], now + age)
            self.assertTrue(all(not r["busy"] and not r["tok_s"] for r in local["rows"]))
            st = dict(self.st, local=local, machines=machines)
            panel = "\n".join(m.local_panel(st, 72))
            self.assertEqual(m.T("h_busy") % 1 in panel, age == 0)
            self.assertNotIn(m.T("idle"), panel)
            if not age:
                self.assertIn(m.T("l_unknown"), panel)
                self.assertIn(m.T("l_unassigned"), "\n".join(m.local_gauges(st, 112)))

    def test_shared_models_keep_activity_and_count_each_output_once_in_either_order(self):
        m, now = self.m, 1790000000
        db = m.open_ledger(":memory:")
        self.addCleanup(db.close)
        active = dict(kind="vllm", port=8000, running=1, counters={}, models=[dict(name=x) for x in ("a", "b")])
        idle = dict(active, kind="sglang", port=30000, running=0)
        def check(speed):
            for services in ([active, idle], [idle, active]):
                m.record_sample(db, {"name": "box"}, dict(services=services), now)
                local = m.local_overview(db, m.latest_samples(db, now), [], now)
                rows = {r["model"]: r for r in local["rows"]}
                self.assertTrue(rows["b"].get("activity_unknown"))
                self.assertEqual(rows["a"]["busy"], bool(speed))
                self.assertEqual(rows["a"]["tok_s"], speed)
                self.assertIn(m.T("h_busy") % 1, "\n".join(m.local_panel(dict(self.st, local=local), 72)))
        check(0)
        for session in ("vllm", "sglang", "proxy"):
            m.add_usage(db, [dict(source="local", uid=session, project="box", session=session,
                                  model="a", ts=now, output=60)])
        check(3)

    def test_ollama_counters_match_default_tag_for_zero_and_positive_deltas(self):
        m, now = self.m, 1790000000
        db = m.open_ledger(":memory:")
        self.addCleanup(db.close)
        for age, count in ((120, 0), (60, 0), (0, 120)):
            svc = dict(kind="ollama", port=11434, running=0, counters={"tiny": {"generation": count}},
                       models=[dict(name="tiny:latest")])
            m.record_sample(db, {"name": "box"}, dict(services=[svc]), now - age)
            rows = m.local_overview(db, m.latest_samples(db, now), [], now)["rows"]
            self.assertEqual([r["model"] for r in rows], ["tiny:latest"])
            self.assertEqual(rows[0]["today_measured"], age != 120)
            self.assertEqual(rows[0]["month_tokens"], count)
            self.assertEqual(rows[0]["tok_s"], count / 60)

    def test_report_keeps_ollama_gaps_separate_from_vllm_counts(self):
        m, now = self.m, 1790000000
        db = m.open_ledger(":memory:")
        self.addCleanup(db.close)
        for age, count in ((60, 0), (0, 60)):
            services = [dict(kind="vllm", port=8000, running=0, counters={"other": {"generation": count}},
                             models=[dict(name="other")]),
                        dict(kind="ollama", port=11434, running=0, counters={"tiny": {"generation": 0}},
                             models=[dict(name="tiny:latest"), dict(name="other:latest")])]
            m.record_sample(db, {"name": "box"}, dict(services=services), now - age)
        gaps = m.token_gaps(db, now - 60, now + 1)
        self.assertEqual(gaps, {"box": (["other:latest"], False)})
        report = m.report_data(db, now - 60, now + 1, "test")
        for render in (m.render_report_text, m.render_report_html):
            self.assertIn("box (other:latest)", render(report, gaps=gaps))
        local = m.local_overview(db, m.latest_samples(db, now), [], now)
        self.assertEqual({r["model"]: r["tok_s"] for r in local["rows"]},
                         {"tiny:latest": 0, "other:latest": 0, "other": 1})
        m.add_usage(db, [dict(source="local", uid="p", ts=now, model="tiny", project="box",
                              session="proxy", output=120)])
        local = m.local_overview(db, m.latest_samples(db, now), [], now)
        self.assertEqual({r["model"]: r["tok_s"] for r in local["rows"]},
                         {"tiny:latest": 2, "other:latest": 0, "other": 1})
        self.assertIn(m.T("h_busy") % 1, "\n".join(m.local_panel(dict(self.st, local=local), 112)))

    def test_reports_tell_uncounted_tokens_from_zero_without_new_json_fields(self):
        now = 1790000000
        svc = lambda kind, port, model, counters: {"kind": kind, "port": port, "running": 0, "counters": counters,
                                                   "models": [{"name": model, "vram_mb": None}]}
        ollama = svc("ollama", 11434, "tiny", {})
        vllm = lambda n: svc("vllm", 8000, "Q", {"Q": {"prompt": n, "generation": n}})
        db = self.m.open_ledger(":memory:")
        self.addCleanup(db.close)
        for ts, n in ((now - 60, 7), (now, 7)):
            for name, services in (("blind", [ollama]), ("zero", [vllm(n)]), ("both", [ollama, vllm(n + (ts == now))])):
                self.m.record_sample(db, {"name": name}, {"cpu": None, "gpus": [], "services": services}, ts)
        span = (now - 3600, now + 1)
        gaps = self.m.token_gaps(db, *span)
        self.assertEqual(gaps, {"blind": (["tiny"], True), "both": (["tiny"], False)})
        rep = self.m.machine_report(db, *span)
        text = self.m.render_machines(rep, gaps=gaps)
        tokens = {ln.split()[0]: ln.split()[-2] for ln in text.splitlines()[1:] if not ln.startswith((" ", "Tok", "kWh", "En"))}
        self.assertEqual(tokens, {"blind": "-", "zero": "0", "both": "2"})
        self.assertIn("Tokens not counted (not zero): blind (tiny), both (tiny).", text)
        self.assertEqual([r["input_tokens"] for r in rep if r["machine"] == "blind"], [0])        # JSON 不變
        self.assertFalse(any("gap" in k or "counted" in k for r in rep for k in r))
        self.assertNotIn("Tokens not counted", self.m.render_machines(rep))
        data = self.m.report_data(db, *span, "x")
        for render in (self.m.render_report_text, self.m.render_report_html):
            self.assertIn("Tokens not counted (not zero): blind (tiny)", render(data, gaps=gaps))
        self.assertEqual(self.m.token_gaps(db, now - 30, now + 1)["zero"], (["Q"], True))         # 只讀到一次：還不知道
        row = next(r for r in rep if r["machine"] == "blind")
        share = lambda r, g: self.m.render_machines([r], gaps=g).splitlines()[1].split()[3]
        self.assertEqual([share(dict(row, ai_share=x), gaps) for x in (None, 0.0, 0.25)], ["-", "-", "25%"])
        self.assertEqual(share(dict(row, ai_share=0.0), {}), "0%")          # 數得到的機器：0% 就是 0%
        self.m.record_sample(db, {"name": "blind"}, {"cpu": None, "gpus": [], "services": [svc("ollama", 11434, "tiny:latest", {})]}, now)
        self.m.add_usage(db, [dict(source="local", uid="p", ts=now, model="tiny", project="blind", session="proxy", output=5)])
        self.assertNotIn("blind", self.m.token_gaps(db, *span))             # proxy 記的名字沒有 :latest

    def many_alerts(self, n=5):
        limits = [dict(self.quotas()[0], source=src, name=name, used_percent=60.0, resets_in=4 * 86400, eta_full=3600 * k)
                  for k, (src, name) in enumerate([(s, w) for s in ("codex", "claude") for w in ("week", "5h", "week:X")][:n], 1)]
        return dict(self.st, limits=limits, alerts=[dict(kind="machine_unreachable", machine="nas", message="nas: SSH timed out")])

    def test_every_overview_alert_has_its_action_once_even_with_long_tips(self):
        self.addCleanup(self.m.set_lang, "en")
        tips = [{"kind": "plan", "text": "LONGTIP%d " % i + "word " * 60} for i in range(4)]
        squash = lambda x: re.sub(r"[\s\u2502|]", "", x)
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            for n in (1, 5):
                for insights in ([], tips):
                    st = dict(self.many_alerts(n), insights=insights)
                    v = self.m.verdict(st)
                    want = [v["actions"][msg] for _lv, msg in v["items"]]
                    for ascii_ in (False, True):
                        for width, height in ((60, 24), (72, 24), (99, 40), (100, 24), (112, 38), (160, 45)):
                            page = self.m.render_live(st, width, height=height, ascii_=ascii_, theme_name="cyber", view="overview")
                            where = (lang, n, bool(insights), ascii_, width)
                            self.assertTrue(all(self.m.vlen(ln) <= width for ln in page.splitlines()), where)
                            split = width - max(36, width // 3) if width >= 100 and not ascii_ else (width - 2) // 2 + 2 if width >= 110 else 0
                            flat = squash("".join(self.m.cell(ln, width)[-(width - split):] if split and lang == "en" else ln
                                                  for ln in page.splitlines()))
                            arrow = ">" if ascii_ else "\u2192"
                            if not split or lang == "en":
                                for text in set(want):
                                    self.assertEqual(flat.count(arrow + squash(text)), want.count(text), where)
                            self.assertEqual(page.count(arrow + " "), len(want), where)
                            # 捲到底看得到每一件，標頭和按鍵提示一直都在
                            seen = "".join(self.m.live_viewport(page, width, height + 1, k)[0] for k in range(0, 90, 5))
                            self.assertEqual(all(ln.strip() in seen for ln in page.splitlines()[:-1]), True, where)

    def test_tips_only_use_the_room_alerts_leave(self):
        self.m.set_lang("en")
        tips = [{"kind": "plan", "text": "SHORT"}, {"kind": "plan", "text": "LONG " * 80}]
        st = dict(self.many_alerts(1), insights=tips)
        page = self.m.render_live(st, 72, height=40, theme_name="cyber", view="overview")
        self.assertIn("TIP  SHORT", page)
        self.assertNotIn("LONG", page)
        self.assertIn("+1 more tips in tab 5", page)
        self.assertIn("LONG LONG", self.m.render_live(st, 72, height=90, theme_name="cyber", view="spend"))     # 全文在花費分頁
        for insights in ([], None):
            self.assertNotIn("TIP", self.m.render_live(dict(st, insights=insights), 72, height=40, theme_name="cyber", view="overview"))
        plain = dict(self.m.verdict(st))
        plain.pop("actions")
        self.assertEqual(self.m.action_lines(plain, plain["items"][0][1], 40), [])         # 舊的 verdict 沒有建議也能畫

    def test_quota_area_has_no_money_and_the_spend_area_keeps_today(self):
        self.addCleanup(self.m.set_lang, "en")
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            for ascii_ in (False, True):
                for width in (60, 112, 160):
                    self.m.set_style(color=False, ascii_=ascii_, theme="cyber")
                    st = dict(self.st, today_usd=9.38)
                    quota = "\n".join(self.m.hero_panel(st, width))
                    self.assertNotIn("$", quota)
                    self.assertNotIn(self.m.T("today"), quota)
                    page = self.m.render_live(st, width, ascii_=ascii_, theme_name="cyber")
                    self.assertIn(self.m.T("today_x") % "$9.38", page, (lang, ascii_, width))
            self.assertTrue(self.m.hero_panel(dict(self.st, limits=[], sources=[]), 72))

    def test_idle_cloud_row_is_red_only_for_the_idle_one(self):
        self.addCleanup(self.m.set_style)
        c = dict(provider="runpod", id="a", name="forgot", gpu="A5000", gpu_count=2, gpu_util=0.5, usd_per_hour=0.44, billing=1, status="running")
        st = dict(self.st, cloud=[c, dict(c, id="b", name="busy", gpu_util=97.0)],
                  alerts=[dict(kind="cloud_idle_billing", provider="runpod", id="a")])
        self.m.set_lang("en")
        for width in (60, 72, 112):
            self.m.set_style(color=True, theme="cyber")
            page = "\n".join(self.m.cloud_panel(st, width))
            self.assertEqual(page.count("38;2;248;113;113m! idle \u00b7 billing"), 1, width)
            self.assertNotIn("idle", "\n".join(self.m.cloud_panel(dict(st, alerts=[]), width)))
            self.assertTrue(all(self.m.vlen(ln) == width for ln in page.splitlines()))

    def test_empty_ledger_says_what_each_command_does(self):
        st = dict(self.st, ledger_empty=True, sources=[], machines=[], limits=[], alerts=[], devices=[], cloud=[],
                  insights=[], forecast={"projected_usd": 300.0})
        self.addCleanup(self.m.set_lang, "en")
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            for width in (60, 72, 112):
                for ascii_, theme in ((False, "cyber"), (True, "cyber"), (False, "classic")):
                    page = self.m.render_live(st, width, height=23, ascii_=ascii_, theme_name=theme, view="overview")
                    self.assertTrue(all(self.m.vlen(ln) <= width for ln in page.splitlines()), (lang, width, theme))
                    squash = lambda x: re.sub(r"[\s\u2502|]+", "", x)
                    flat = squash(page) + (squash("".join(ln[(width - 2) // 2 + 2:] for ln in page.splitlines()))
                                           if width >= 110 else "")       # ASCII 寬版左右並排：右欄自己接起來看
                    for cmd, key in (("--doctor", "em_doctor"), ("--sync", "em_sync")):
                        self.assertIn(cmd, page)
                        self.assertIn(re.sub(r"\s+", "", self.m.T(key)), flat, (lang, width, theme))
                page = self.m.render_live(st, width, height=23, theme_name="cyber", view="overview")
                self.assertIn("$300.00", page)             # 沒有用量，月費還是要付
                self.assertLessEqual(len(page.splitlines()), 23)

    def test_warning_word_is_the_same_everywhere(self):
        self.addCleanup(self.m.set_lang, "en")
        for lang, word in (("en", "WARNING"), ("zh", "注意")):
            self.m.set_lang(lang)
            self.assertEqual((self.m.T("v_warn"), self.m.T("h_warn")), (word, word))
            self.assertEqual(self.m.verdict(self.st)["word"], word)

    def test_small_shares_and_missing_readings_are_not_zero(self):
        self.m.set_lang("en")
        self.assertEqual([self.m.fee_pct({"value_ratio": round(x, 2), "fee_ratio": x}) for x in (0, .001, .006, .78)],
                         ["0%", "<1%", "<1%", "78%"])
        self.assertEqual(self.m.fee_pct({"value_ratio": 0.2}), "20%")          # 舊資料沒有 fee_ratio
        blind = dict(self.st["machines"][0], mem_used=None, mem_total=16000)
        self.assertNotIn("MEM", "\n".join("".join(x) for x in self.m.machine_gauges(blind)))
        self.assertTrue(self.m.render_live(dict(self.st, machines=[blind]), 112, height=40, theme_name="cyber", view="overview"))
        row = {"who": "a", "month": "2026-09", "sources": {}, "total_cost_usd": 0, "energy_measured": True}
        for kwh in ({}, {"kwh": None}):
            self.assertIn("0.00", self.m.render_lab([dict(row, **kwh)], dict(row, who="Total", **kwh), []))

    def test_hypothetical_savings_are_separate_from_actual_value(self):
        self.m.set_lang("en")
        row = dict(model="q", machine="mac", busy=False, tok_s=0, today_tokens=10, month_tokens=20, api_usd=0.2)
        lo = dict(rows=[row], today_tokens=10, month_tokens=20, api_usd=0.2, power_usd=0.01, compare="cloud")
        cost = {"month": {"local_tokens": 20, "saved_usd": 0.36, "compare": "cloud", "kwh": 0.1, "co2_kg": None},
                "light": {"requests": 0}}
        page = self.m.render_live(dict(self.st, local=lo, local_cost=cost), 112, height=60, theme_name="cyber", view="local")
        self.assertIn("$0.20", page)                    # 有實際輸入輸出：不再放各半的猜測，只指路
        self.assertNotIn("$0.36", page)
        self.assertNotIn("WHAT-IF", page)
        self.assertIn("computai --local-cost", page)
        light = {"requests": 7, "api_usd": 1.23, "quota_share": 0.1, "local_elec_usd": 0.01}
        tips = dict(cost, light=light, best={"model": "q", "machine": "mac"})
        page = self.m.render_live(dict(self.st, local=lo, local_cost=tips), 112, height=60, theme_name="cyber", view="local")
        actual, guess = page.split("WHAT-IF")
        self.assertIn("7 light requests", guess)         # 輕量請求的建議留著
        self.assertNotIn("$0.36", page)
        unpriced = dict(lo, compare=None, api_usd=0, rows=[dict(row, api_usd=None)])
        page = self.m.render_live(dict(self.st, local=unpriced, local_cost=cost), 112, height=60, theme_name="cyber", view="local")
        actual, guess = page.split("WHAT-IF")
        self.assertNotIn("$0.36", actual)
        self.assertIn("$0.36", guess)                    # 算不出實際價值時才用假設

    def local(self, **change):
        row = dict(model="q", machine="mac", busy=False, tok_s=0, today_tokens=10, month_tokens=20, api_usd=0.2)
        return dict(dict(rows=[row], today_tokens=10, month_tokens=20, api_usd=0.2, power_usd=None, compare="cloud"), **change)

    def test_actual_api_value_reaches_every_output_and_is_never_cut(self):
        sources = [dict(source="local", tokens=20, cost_usd=0)]
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            st = dict(self.st, local=self.local(), sources=sources, energy=[])
            words = self.m.T("w_at_api").split()
            for kw in (dict(theme_name="cyber"), dict(theme_name="classic"), dict(theme_name="cyber", view="spend"),
                       dict(theme_name="cyber", view="overview", ascii_=True)):
                for width in (60, 72, 112):
                    page = self.m.render_live(st, width, **kw)
                    self.assertIn("$0.20", page, (lang, width, kw))
                    self.assertTrue(all(w in page for w in words), (lang, width, kw))
            self.m.set_style(color=False, theme="cyber")
            for width in range(60, 113):
                text = " ".join(ln.strip("\u2502 ") for ln in self.m.local_panel(st, width))
                squash = lambda x: re.sub(r"[\s\u2502]", "", x)
                for want in (self.m.T("l_worth_only") % "$0.20", self.m.T("kwh_wait"), "computai --local-cost"):
                    self.assertIn(squash(want), squash(text), (lang, width))
        self.m.set_lang("en")

    def test_watts_do_not_become_measured_energy(self):
        self.st.update(forecast={"projected_usd": 300.0}, daily={"days": [], "sources": {}})   # 其他金額都不是 0
        base = {"machine": "mac", "kwh": 0.0, "ai_kwh": 0.0, "ai_share": None, "covered_hours": 0.0, "energy_cost_usd": 0.0,
                "input_tokens": 0, "output_tokens": 0, "j_per_token": None}
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            word = self.m.T("kwh_wait")                # 有瓦數、等第二次讀數；跟網頁的 kWh pending 同一個詞
            self.assertIn(word, self.m.T("w_now_power"))
            for energy in ([], [base], [dict(base, energy_measured=False)]):
                st = dict(self.st, energy=energy, local=self.local())
                for kw in (dict(theme_name="cyber"), dict(theme_name="classic")) + tuple(
                        dict(theme_name="cyber", view=v, height=60) for v in ("overview", "machines", "local", "spend")):
                    for width in (72, 112, 160):
                        page = self.m.render_live(st, width, **kw)
                        if (kw.get("view"), width) != ("overview", 72):       # 窄版總覽只寫瓦數，沒有度數可以標
                            self.assertIn(word, page, (lang, kw, width))
                        self.assertNotIn("0.00 kWh", page)
                        self.assertNotIn("0.00 \u5ea6", page)
                        self.assertNotIn("$0.00", page)
            real = dict(base, energy_measured=True, covered_hours=2.0, ai_share=0.0)      # 量到 0 度是真的讀數
            page = self.m.render_live(dict(self.st, energy=[real], local=self.local(power_usd=0.0)), 112, height=60,
                                      theme_name="cyber", view="machines")
            self.assertIn("0.00 kWh", page)
            self.assertNotIn(word, page)
            blind = dict(self.st, energy=[base], machines=[dict(m, power_w=None, history=dict(m["history"], power=[]))
                                                           for m in self.st["machines"]])
            for width in (72, 112):                    # 沒有功率讀數是感測缺失，等再久也不會有度數
                page = self.m.render_live(blind, width, height=60, theme_name="cyber", view="machines")
                self.assertIn(self.m.T("kwh_no_power"), page)
                self.assertNotIn(word, page)
        self.m.set_lang("en")

    def test_waiting_for_energy_is_explained_once_per_screen(self):
        self.addCleanup(self.m.set_lang, "en")
        one = self.st["machines"][0]
        two = [dict(one, stale=False, age=0), dict(one, machine="gpubox", stale=False, age=0)]
        row = {"kwh": 0.0, "ai_kwh": 0.0, "ai_share": None, "covered_hours": 0.0, "energy_cost_usd": 0.0,
               "input_tokens": 5, "output_tokens": 5, "j_per_token": None, "energy_measured": False}
        real = dict(row, machine="gpubox", energy_measured=True, kwh=1.0)
        st = dict(self.st, machines=two, alerts=[], limits=[], energy=[dict(row, machine=m["machine"]) for m in two])
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            word = self.m.T("kwh_wait")
            for width in (60, 72, 112, 160):
                page = self.m.render_live(st, width, height=80, theme_name="cyber", view="machines")
                self.assertEqual(page.count(word), 1, (lang, width))
                self.assertNotIn("(mac", page)
                part = self.m.render_live(dict(st, energy=[real]), width, height=80, theme_name="cyber", view="machines")
                self.assertIn("(mac)", part)                                          # 只有一台在等：說是哪一台
                self.assertIn("1.00 kWh", part) if width == 112 else None
            body = len(self.m.render_live(st, 72, height=80, theme_name="cyber", view="machines").splitlines())
            for height in range(20, body + 2):                                         # 統一說明放不下就每台各寫短句
                page = self.m.render_live(st, 72, height=height, theme_name="cyber", view="machines")
                self.assertIn(page.count(word), (1, 2), (lang, height))
                self.assertEqual(page.count(word) == 1, "--web" in page.rsplit("\n", 1)[0], (lang, height))

    def test_live_watts_without_energy_say_what_to_do(self):
        flat = lambda x: re.sub(r"[\s\u2502|]", "", x)
        base = dict(self.st, energy=[], local=self.local(), forecast={"projected_usd": 300.0}, daily={"days": [], "sources": {}})
        real = {"machine": "mac", "energy_measured": True, "kwh": 0.0, "ai_kwh": 0.0, "ai_share": 0.0, "covered_hours": 1.0,
                "energy_cost_usd": 0.0, "input_tokens": 0, "output_tokens": 0, "j_per_token": None}
        self.addCleanup(self.m.set_lang, "en")
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            hint = flat(self.m.T("energy_hint") % "")
            self.assertTrue(hint.startswith(flat(self.m.T("kwh_wait"))))
            for ascii_ in (False, True):
                for width in (60, 72, 112, 160):
                    for view in (None, "overview", "machines", "local", "spend"):
                        kw = dict(theme_name="cyber", ascii_=ascii_, view=view)
                        page = self.m.render_live(base, width, height=60 if view else None, **kw)
                        if view != "overview" or width >= 100 or ascii_:         # 有地方就寫完整的一句，不切字
                            joined = flat(page)
                            if view == "overview" and not ascii_:                # 和右邊的面板並排：只看機器面板那一欄
                                joined = flat("".join(ln.split("\u2502")[1] for ln in page.splitlines() if ln.count("\u2502") >= 4))
                            parts = [hint] if view else [       # --once 寬的時候是左右兩欄，折行後逐行找
                                flat(ln) for ln in self.m.energy_hint(base, ((width - 2) // 2 if width >= 150 else width) - 2)]
                            self.assertEqual("".join(parts), hint)
                            for part in parts:
                                self.assertIn(part, joined, (lang, ascii_, width, view))
                        rows = page.splitlines()[:None if view else -1]           # --once 的頁尾按鍵說明不在這裡檢查
                        self.assertTrue(all(self.m.vlen(ln) <= width for ln in rows), (lang, width, view))
                        done = self.m.render_live(dict(base, energy=[real]), width, height=60 if view else None, **kw)
                        self.assertNotIn(hint[:12], flat(done))
            for view in ("overview", "machines", "local", "spend"):             # 矮螢幕：放不下就只留短的，不多佔一列
                for width in (72, 112):
                    short = self.m.render_live(base, width, height=12, theme_name="cyber", view=view)
                    self.assertNotIn("--web " + ("running" if lang == "en" else "保持"), short)
        off = dict(base, machines=[dict(m, power_w=None) for m in base["machines"]])
        self.assertEqual(self.m.energy_hint(off, 80), [])                         # 沒有瓦數，等第二次讀數也不會有度數

    def test_static_numbers_use_plain_signs_and_units(self):
        self.m.set_lang("en")
        st = dict(self.st, today_usd=9.38, limits=[dict(self.quotas()[0], used_percent=64)])
        page = self.m.render_live(st, 112, height=40, theme_name="cyber", view="overview")
        for text, unit in (("36%", ""), ("$9.38", "")):
            for row in self.m.big_num(text, unit):
                self.assertIn(row.strip(), page)
        self.assertRegex(page, r"\u2580 +%")                                      # % 是一般大小的字
        self.assertRegex(page, r"\$ [\u2580\u2584\u2588]")
        page = self.m.render_live(st, 112, ascii_=True, theme_name="cyber")
        self.assertRegex(page, r"\| 36% ")                                        # ASCII 直接寫數字，不用 # 拼
        self.assertIn("$9.38", page)
        long = self.m.render_live(dict(st, today_usd=123456789.0), 60, height=40, theme_name="cyber", view="overview")
        self.assertIn(" $123,456,789 ", long)                                     # 大字放不下就寫一般數字

    def test_tile_never_cuts_a_digit_off_a_large_bill(self):
        self.m.set_style(color=False, theme="cyber")
        for usd in (300.0, 1234.56, 12345.67):
            for width in (24, 27, 40):
                text = self.m.fmt_usd(usd)
                lines = self.m.tile("X", (text, "", None), [], width)
                body = "\n".join(ln[2:-2].rstrip() for ln in lines[1:5])
                whole = ["\n".join(x.rstrip() for x in self.m.big_num(t)) for t in (text, text.split(".")[0])]
                self.assertTrue(text in body or any(w in body for w in whole), (usd, width))

    def test_missing_exchange_rate_keeps_energy_without_inventing_a_price(self):
        self.m.set_lang("en")
        e = {"machine": "mac", "energy_measured": True, "kwh": 1.5, "ai_share": 0.5, "covered_hours": 3.0, "energy_cost_usd": None,
             "input_tokens": 0, "output_tokens": 0, "j_per_token": None}
        st = dict(self.st, energy=[e], local=self.local(), forecast={"projected_usd": 300.0}, daily={"days": [], "sources": {}})
        for view in ("overview", "machines"):
            page = self.m.render_live(st, 112, height=60, theme_name="cyber", view=view)
            self.assertIn("1.50 kWh", page)
            self.assertNotIn("$0.00", page)
            self.assertNotIn("Energy unmeasured", page)
            self.assertNotIn("kWh pending", page)
        self.assertNotRegex("\n".join(self.m.local_panel(st, 112)), "Energy unmeasured|kWh pending")

    def test_one_sample_is_a_reading_not_a_trend(self):
        self.m.set_lang("en")
        self.m.set_style(color=False, theme="cyber")
        machine = self.st["machines"][0]
        dots = lambda text: [c for c in text if "\u2800" <= c <= "\u28ff"]
        one = "\n".join(self.m.machine_panel(machine, 112))
        self.assertEqual(dots(one), [])
        self.assertIn("load ", one)
        two = dict(machine, history=dict(machine["history"], cpu=[10, 20]))
        self.assertTrue(dots("\n".join(self.m.machine_panel(two, 112))))

    def test_wide_machine_panel_adds_measured_month_numbers(self):
        e = {"machine": "mac", "energy_measured": True, "kwh": 12.4, "ai_share": 0.63, "covered_hours": 210.5, "energy_cost_usd": 1.98,
             "input_tokens": 100000, "output_tokens": 20000, "j_per_token": 3.1}
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            self.m.set_style(color=False, theme="cyber")
            for width in (60, 79, 100, 112, 149):
                rows = self.m.machine_panel(self.st["machines"][0], width, e)
                text = "\n".join(rows)
                self.assertTrue(all(self.m.vlen(ln) == width for ln in rows), (lang, width))
                self.assertIn("12.40", text)                           # 寬窄都看得到，而且只寫一次
                self.assertEqual(text.count("12.40"), 1)
                for word in ("$1.98", "100k", "210.5", "3.1 J"):
                    self.assertEqual(word in text, width >= 100, (lang, width, word))
        self.m.set_lang("en")

    def test_wide_spend_chart_needs_two_days_and_room(self):
        self.m.set_lang("en")
        days = ["2026-09-%02d" % d for d in range(8, 22)]
        title = "SUBSCRIPTION VALUE BY DAY"
        def page(values, width=112, height=60, **kw):
            daily = {"days": days, "sources": {"claude": values, "cloud": [50.0] * 14}}
            return self.m.render_live(dict(self.st, daily=daily), width, height=height, theme_name="cyber", view="spend", **kw)
        self.assertNotIn(title, page([0.0] * 13 + [5.0]))         # 只有一天：不畫走勢
        values = [0.0] * 10 + [2.5, 0.0, 10.0, 5.0]
        text = page(values)
        self.assertIn(title, text)
        self.assertIn("14-day total $17.50", text)                 # 雲端實付不混進訂閱的等值
        self.assertIn("busiest 09-20 at $10.00", text)
        self.assertLess(text.index(title), text.index("ALERTS"))
        for kw in (dict(width=72), dict(height=20)):
            self.assertNotIn(title, page(values, **kw))
        ascii_ = "\n".join(self.m.daily_panel(dict(self.st, daily={"days": days, "sources": {"claude": values}}), 112)) \
            if self.m.set_style(ascii_=True, theme="cyber") is None else ""
        ascii_.encode("ascii")
        self.assertIn("#####", ascii_)
        self.m.set_style()

    def test_limits_schedule_is_in_clock_order_and_skips_old_forecasts(self):
        limits = self.quotas()
        limits[0].update(resets_in=3 * 86400, eta_full=7200)
        limits[1].update(age=7 * 3600, eta_full=60, resets_in=3600)     # 舊讀數：重置時間照寫，不預測
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            rows = self.m.limits_ahead(dict(self.st, limits=limits[:2]), 112)[1:-1]
            self.assertEqual(len(rows), 3)
            self.assertEqual([self.m.T("na_out") in ln for ln in rows], [False, True, False])
            clock = lambda s: __import__("time").strftime("%m-%d %H:%M", __import__("time").localtime(self.st["time"] + s))
            for ln, sec in zip(rows, (3600, 7200, 3 * 86400)):
                self.assertIn(clock(sec), ln)
        self.m.set_lang("en")
        for width, height, shown in ((112, 60, True), (112, 23, False), (72, 70, False)):
            page = self.m.render_live(dict(self.st, limits=limits), width, height=height, theme_name="cyber", view="limits")
            self.assertEqual("COMING UP" in page, shown, (width, height))
            self.assertLessEqual(len(page.splitlines()), height)

    def test_every_overview_limit_states_its_reset_once_and_outside_the_title(self):
        limits = self.quotas()
        limits[0].update(eta_full=600)
        limits[1].update(age=7 * 3600)
        limits[2].update(projected_pct=None)
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            self.m.set_style(color=False, theme="cyber")
            for r in limits + [dict(limits[3], used_percent=100)]:
                for width in (52, 70, 108):
                    rows = self.m.limit_hero(r, width)
                    self.assertNotIn("2h00m", rows[0], (lang, width))
                    self.assertEqual("".join(rows[1:]).count("2h00m"), 1, (lang, width))
        self.m.set_lang("en")

    def test_used_up_quota_states_its_reset_once(self):
        self.m.set_lang("en")
        self.m.set_style(color=False, theme="cyber")
        full = dict(self.quotas()[0], used_percent=100)
        self.assertEqual("\n".join(self.m.limit_hero(full, 70)).count("2h00m"), 1)

    def test_overview_labels_full_month_value_and_estimated_bill(self):
        self.m.set_lang("en")
        self.st.update(total_cost_usd=111.27, forecast={"projected_usd": 300})
        page = self.m.render_live(self.st, 112, height=38, theme_name="cyber", view="overview")
        self.assertIn("API value $111.27", page)
        self.assertIn("Est. bill $300.00", page)
        self.assertLess(page.index("Est. bill $300.00"), page.index("API value $111.27"))
        big = self.m.big_num("$300")[1].strip()
        self.assertIn(big, page)                                    # 大字是要付的錢，不是等值價值
        self.assertNotIn(self.m.big_num("$111")[1].strip(), page)

    def test_bill_leads_and_stays_exact_at_every_size(self):
        self.st.update(total_cost_usd=98765.43, forecast={"projected_usd": 299.99, "over_budget": True, "budget_usd": 200})
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            for width, height in ((60, 23), (72, 23), (72, 60), (100, 38), (160, 40)):
                page = self.m.render_live(self.st, width, height=height, theme_name="cyber", view="overview")
                bill = self.m.T("bill") + " $299.99"
                self.assertIn(bill, page, (lang, width, height))
                self.assertLess(page.index(bill), page.index("$98,765"), (lang, width, height))
                self.assertTrue(all(self.m.vlen(ln) <= width for ln in page.splitlines()))
            lines = self.m.spend_lines(self.st, 60)
            self.assertIn("$299.99", lines[0])
        self.m.set_lang("en")
        page = self.m.render_live(self.st, 72, height=23, color=True, theme_name="cyber", view="overview")
        self.assertIn("38;2;248;113;113m$299.99", page)            # 超過預算：紅字

    def plans(self, **forecast):
        """兩個訂閱、一個雲端：本月至今用了多少、整月月費多少。"""
        plan = lambda name, fee, ratio: {"name": name, "usd": fee, "fee_in_range": fee, "value_ratio": ratio}
        src = lambda s, usd, **kw: dict(dict(source=s, cost_usd=usd, tokens=1000, requests=1, plan=None, plan_missing=False), **kw)
        days = ["2026-09-%02d" % d for d in range(8, 22)]
        f = dict({"projected_usd": 300.0, "subscriptions_usd": 300.0, "variable_so_far_usd": 0.0, "variable_by_source": {},
                  "missing_electricity": True}, **forecast)
        return dict(self.st, limits=[], alerts=[], energy=[], forecast=f, total_cost_usd=323.66, today_usd=9.38,
                    sources=[src("claude", 77.66, plan=plan("Claude Max 5x", 100.0, 0.78)),
                             src("codex", 246.0, plan=plan("ChatGPT Pro", 200.0, 1.23))],
                    daily={"days": days, "sources": {"claude": [2.0] * 14, "codex": [3.0] * 14}})

    def test_spend_reads_the_full_month_bill_before_any_api_value(self):
        self.addCleanup(self.m.set_lang, "en")
        st = self.plans()
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            for ascii_ in (False, True):
                bill, value = (self.m.T(k).replace("\u00b7", "|" if ascii_ else "\u00b7") for k in ("sp_bill", "sp_value"))
                for width, height in ((60, 60), (72, 23), (112, 37), (112, 60), (160, 40)):
                    page = self.m.render_live(st, width, height=height, ascii_=ascii_, theme_name="cyber", view="spend")
                    where = (lang, ascii_, width, height)
                    self.assertTrue(all(self.m.vlen(ln) <= width for ln in page.splitlines()), where)
                    top = page.index(bill % "2026-09")
                    self.assertLess(top, page.index(value), where)
                    first = page.index("$ \u2580") if width >= 100 and not ascii_ else page.index("$")
                    self.assertLess(first, page.index(value), where)
                    self.assertLess(page.index("$300.00"), page.index("$323.66"), where)
                    self.assertLess(page.index("$323.66"), page.index("$77.66"), where)
                    squash = lambda x: re.sub(r"[\s\u2502|]", "", x)
                    for word in ("Claude Max 5x", "78%", "123%", self.m.T("d14"), "$9.38"):   # 來源、比例、歷史都在
                        self.assertIn(squash(word), squash(page), where)
                    if width < 100 or ascii_:
                        self.assertIn(squash(self.m.T("sp_wait_power")), squash(page), where)
                    else:
                        self.assertIn(self.m.T("sp_wait_power"), page, where)
            blind = dict(st, machines=[dict(m, power_w=None) for m in st["machines"]])
            self.assertIn(self.m.T("sp_no_power"), self.m.render_live(blind, 112, height=60, theme_name="cyber", view="spend"))

    DAYS = {"claude": [4.59, 8.29, 3.53, 7.56, 4.55, 3.52, 2.92, 5.1, 4.38, 6.73, 5.57, 8.31, 6.14, 5.52],
            "codex": [3.56, 3.82, 0.97, 2.18, 3.68, 1.0, 1.62, 1.17, 2.45, 4.06, 1.62, 1.29, 2.33, 3.86], "hidden": [999.0] * 14}

    def test_any_day_reads_as_date_bar_and_amount_without_an_axis(self):
        self.addCleanup(self.m.set_lang, "en")
        st = self.plans()
        st["daily"]["sources"] = dict(self.DAYS)
        total = [a + b for a, b in zip(self.DAYS["claude"], self.DAYS["codex"])]
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            for ascii_, marks in ((False, "\u2588\u2592"), (True, "#=")):
                for width in (60, 72, 105):
                    page = self.m.render_live(st, width, height=60, ascii_=ascii_, theme_name="cyber", view="spend")
                    where, size = (lang, ascii_, width), {}
                    self.assertTrue(all(self.m.vlen(ln) <= width for ln in page.splitlines()), where)
                    for day, value in zip(st["daily"]["days"], total):
                        found = re.findall(r"%s ([%s]+) +\$(\d+\.\d\d)" % (day[-5:], marks), page)
                        self.assertEqual([x[1] for x in found], ["%.2f" % value], where + (day,))
                        size[value] = len(found[0][0])
                    most = max(total)                       # 每一條都從零開始、同一個尺度；看不到的來源不影響
                    for value, cells in size.items():
                        self.assertLessEqual(abs(cells - value / most * size[most]), 0.5, where)
                    for k, name in enumerate(("Claude Code", "Codex")):
                        self.assertIn("%s %s %s" % (marks[k], name, self.m.T("today_x") % ("$%.2f" % (5.52, 3.86)[k])), page, where)
                    if ascii_ and lang == "en":
                        page.encode("ascii")
        self.m.set_lang("en")
        page = self.m.render_live(st, 72, height=23, theme_name="cyber", view="spend")
        visible, _ = self.m.live_viewport(page, 72, 24)
        for word in ("$300.00", "78% of full", "123% of full", "09-14", "$4.54", "09-21", "$9.38"):   # 不用捲動
            self.assertIn(word, visible)

    def test_wide_chart_lists_every_day_and_source_under_its_date(self):
        self.addCleanup(self.m.set_lang, "en")
        st = self.plans()
        st["daily"]["sources"] = dict(self.DAYS)
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            rows = self.m.daily_panel(st, 112)
            self.assertTrue(all(self.m.vlen(ln) <= 112 for ln in rows))
            dates = next(ln for ln in rows if "09-14" in ln)
            for name, want in ((self.m.T("dc_total"), "$4.54"), ("Claude", "$2.92"), ("Codex", "$1.62")):
                row = next(ln for ln in rows if " %s " % name in ln and "$" in ln and "14" not in ln.split("$")[0])
                self.assertEqual(self.m.vlen(row[:row.index(want)]), self.m.vlen(dates[:dates.index("09-14")]), (lang, name))
            page = self.m.render_live(st, 112, height=60, theme_name="cyber", view="spend")
            self.assertNotIn("\u2592", page)                          # 同一份歷史不畫兩次
        self.m.set_lang("en")
        self.assertEqual(self.m.daily_panel(st, 105), [])              # 放不下整張表：改用橫條

    def test_daily_rows_with_little_or_other_history(self):
        self.m.set_lang("en")
        self.m.set_style(color=False, theme="cyber")
        page = lambda st: "\n".join(self.m.usage_panel(st, 72))
        st = self.plans()
        st["daily"]["sources"] = {}
        self.assertNotIn("last 14 days", page(st))
        st["daily"]["sources"] = {"claude": [0.0] * 6 + [4.54] + [0.0] * 7}      # 只有一天：只寫那一天
        self.assertRegex(page(st), r"09-14 \u2588+ \$4\.54")
        self.assertNotIn("09-15", page(st))
        st["sources"].append(dict(source="cloud", cost_usd=30.0, tokens=0, requests=0, plan=None, plan_missing=False))
        st["daily"]["sources"] = dict(self.DAYS, cloud=[0.0] * 12 + [10.0, 20.0])
        text = page(st)
        self.assertRegex(text, r"09-21 \u2588+\u2592+ +\$9\.38")                 # 實付的錢不加進訂閱的等值
        self.assertRegex(text, r"09-21 \u2588+ +\$20\.00")
        early = dict(st, sources=[])                                              # 月初還沒用，前幾天的照樣看得到
        self.assertRegex(page(early), r"09-14 \u2588+\u2592+ +\$4\.54")
        self.m.set_style()

    def test_plan_ratios_are_neutral_and_name_both_amounts(self):
        self.m.set_lang("en")
        self.addCleanup(self.m.set_style)
        st = self.plans()
        colours = ("38;2;251;191;36m", "38;2;74;222;128m", "38;2;248;113;113m")      # 琥珀、綠、紅
        for width in (72, 112):
            for ln in self.m.render_live(st, width, color=True, height=60, theme_name="cyber", view="spend").splitlines():
                if "/mo fee" in ln:
                    self.assertFalse([c for c in colours if c in ln], ln)
            page = self.m.ANSI.sub("", self.m.render_live(st, width, color=True, height=60, theme_name="cyber", view="spend"))
            self.assertIn("78% of full $100.00/mo fee (Claude Max 5x)", page)
            self.assertIn("123% of full $200.00/mo fee (ChatGPT Pro)", page)
        for width in (100, 112):
            page = self.m.render_live(st, width, color=True, height=60, theme_name="cyber", view="overview")
            line = next(ln for ln in page.splitlines() if "78%" in self.m.ANSI.sub("", ln))
            self.assertFalse([c for c in colours if c in line])
            self.assertIn("API value so far vs full-month fee: Claude Code 78% \u00b7 Codex 123%", self.m.ANSI.sub("", line))
            self.assertNotRegex(self.m.ANSI.sub("", page), r"\d\.\dx")
        self.assertEqual([self.m.fee_pct({"value_ratio": v}) for v in (None, 0, 0.004, 0.78, 24.5)],
                         [None, "0%", "<1%", "78%", "2450%"])

    def test_bill_lists_what_it_contains_and_what_is_missing(self):
        self.m.set_lang("en")
        self.m.set_style(color=False, theme="cyber")
        st = self.plans(projected_usd=325.5, variable_so_far_usd=15.25, variable_by_source={"electricity": 1.25, "runpod": 14.0})
        measured = {"machine": "mac", "energy_measured": True, "kwh": 5.0, "energy_cost_usd": 1.25}
        text = " ".join(self.m.bill_lines(dict(st, energy=[measured]), 200))
        for word in ("$325.50", "Subscriptions $300.00", "Electricity $1.25", "$14.00 so far", "about $10.25 more by month end",
                     "Some electricity not included"):
            self.assertIn(word, text)
        st["forecast"]["missing_electricity"] = False
        self.assertNotIn("not included", " ".join(self.m.bill_lines(dict(st, energy=[measured]), 200)))
        st["sources"][0].update(plan=None, plan_missing=True)
        self.assertIn("Claude Code fee not set: not included", " ".join(self.m.bill_lines(st, 200)))
        st["forecast"].update(over_budget=True, budget_usd=200.0)
        for big in (False, True):
            self.assertIn("over the $200.00 budget", "\n".join(self.m.bill_lines(st, 108, big)))
        st["sources"].append(dict(source="runpod", cost_usd=14.0, tokens=0, plan=None))
        self.assertIn("includes $14.00 actually spent", self.m.value_line(st))      # 合計裡有真的花掉的錢

    def test_short_machines_tab_shows_every_reading_once(self):
        self.addCleanup(self.m.set_lang, "en")
        mac = self.st["machines"][0]
        gpu = dict(vendor="nvidia", model="RTX", util=90, mem_used=30000, mem_total=81920, temp=70, power=320, history=[90], idx=0)
        box = dict(mac, machine="gpubox", gpus=[gpu, dict(gpu, idx=1)], ai_active=True)
        st = dict(self.st, machines=[box, mac], energy=[],
                  limits=[dict(self.quotas()[0], eta_full=42600, resets_in=259200)], alerts=[])
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            page = self.m.render_live(st, 72, height=23, theme_name="cyber", view="machines")
            visible, _ = self.m.live_viewport(page, 72, 24)
            self.assertEqual(visible.splitlines(), page.splitlines())                 # 不用捲動
            for name in ("gpubox", "mac"):
                self.assertEqual(sum(ln.startswith("\u256d\u2500 " + name) for ln in page.splitlines()), 1)
            for word, count in (("ollama:11434", 2), ("CPU", 2), ("MEM", 2), ("G0", 2), ("G1", 1), ("PWR", 2), (" SSH ", 2),
                                ("\u25cf mac", 0), ("\u25cf gpubox", 0)):
                self.assertEqual(page.count(word), count, (lang, word))
        self.m.set_lang("en")
        tall = self.m.render_live(st, 72, height=60, theme_name="cyber", view="machines")
        self.assertIn("\u251c", tall)                                                 # 有空間就保留原本的來源列

    def test_ascii_stale_sample_retains_hardware_without_live_estimates(self):
        m = self.m
        m.set_lang("en")
        m.set_style(ascii_=True, theme="classic")
        machine = m.latest_samples(self.db, 1790000400)[0]
        compact = m.machine_compact(machine, 72)
        detail = "\n".join(m.machine_panel(machine, 112))
        for text in (compact, detail):
            text.encode("ascii")
            self.assertIn("stale", text)
            self.assertIn("Apple M3", text)
            self.assertNotIn("no GPU", text)
        self.assertNotIn("0 W", detail)
        self.assertNotIn("free:", detail)

    def test_short_screen_flags_old_limit_and_keeps_plan_cost_without_activity(self):
        self.m.set_lang("en")
        self.st["limits"][0].update(age=25200, used_percent=20)
        page = self.m.render_live(self.st, 80, height=23, theme_name="cyber", view="overview")
        self.assertIn("seen 7h00m ago", page)
        st = dict(self.st, ledger_empty=True, sources=[], machines=[], limits=[], alerts=[], devices=[],
                  forecast={"projected_usd": 100.0})
        page = self.m.render_live(st, 80, height=23, theme_name="cyber", view="overview")
        self.assertIn("$100.00", page)
        self.assertIn("--doctor", page)

    def test_short_screen_keeps_quota_reset_and_machine_readings(self):
        self.m.set_lang("en")
        page = self.m.render_live(self.st, 72, height=23, theme_name="cyber", view="overview")
        visible, _ = self.m.live_viewport(page, 72, 24)
        for label in ("Codex", "3% left", "1h00m", "TODAY", "MACHINES", "mac"):
            self.assertIn(label, visible)

    def test_offline_count_does_not_duplicate_an_old_sample(self):
        st = dict(self.st, alerts=[{"kind": "machine_unreachable", "machine": "mac"}])
        self.assertEqual(self.m.node_counts(st), (0, 1))
        st["alerts"][0]["machine"] = "other"
        self.assertEqual(self.m.node_counts(st), (1, 2))

    def test_history_and_daily(self):
        os.environ["COMPUTAI_FAKE_NOW"] = "1790000060"
        self.m.sample_machines(self.db)
        mac = self.m.latest_samples(self.db)[0]
        self.assertEqual(len(mac["history"]["gpu"]), 2)
        self.assertEqual(mac["host"], "mac")
        self.assertEqual(mac["gpus"][0]["model"], "Apple M3 10-core")
        self.assertEqual(len(mac["gpus"][0]["history"]), 2)
        self.assertEqual(mac["mem_total"], 16384)
        d = self.m.daily_costs(self.db, 3)
        self.assertEqual(len(d["days"]), 3)
        self.assertEqual(d["sources"]["claude"][-1], 20.0)   # 今天（9/21）那筆 $20

    def test_stale_inference_is_unknown_and_recovers(self):
        t = 1790000000
        self.db.execute("UPDATE samples SET ai_active = 1")
        for age, stale in ((300, False), (301, True)):
            ms = self.m.latest_samples(self.db, t=t + age)
            self.assertEqual(ms[0]["stale"], stale)
            self.assertEqual(ms[0]["ai_active"], not stale)
            self.assertEqual(ms[0]["services"][0]["busy"], not stale)
            lo = self.m.local_overview(self.db, ms, [], t=t + age)
            self.assertEqual(lo["rows"][0]["stale"], stale)
            self.assertEqual(lo["rows"][0]["busy"], not stale)
            if stale:
                self.assertIsNone(ms[0]["power_w"])
                self.assertEqual(ms[0]["services"][0]["tok_s"], 0)
                self.m.set_lang("en")
                text = "\n".join(self.m.local_panel({"local": lo}, 120))
                self.assertIn("stale", text)
                self.assertNotIn("generating", text)
        self.assertEqual(self.db.execute("SELECT ai_active FROM samples").fetchone()[0], 1)
        self.db.execute("UPDATE samples SET ts = ?", (t + 302,))
        self.assertFalse(self.m.latest_samples(self.db, t=t + 302)[0]["stale"])

    def test_live_render_has_three_areas(self):
        text = self.m.render_live(self.st, 90)
        for title in ("COMPUTE", "AI SUBSCRIPTIONS", "ALERTS", "\u2500 mac "):
            self.assertIn(title, text)
        self.assertIn("ollama:11434", text)
        self.assertIn("qwen3:0.6b", text)
        self.assertIn("mac: qwen3:0.6b is loaded but has not been used", text)
        self.assertIn("free the memory", text)                  # 長的警示會折行，不會被切掉
        self.assertTrue(all(self.m.vlen(ln) <= 90 for ln in text.splitlines()))
        wide = self.m.render_live(self.st, 160)
        self.assertTrue(any("COMPUTE" in ln and "LOCAL MODELS" in ln for ln in wide.splitlines()))  # 兩欄
        ascii_ = self.m.render_live(self.st, 90, ascii_=True)
        self.assertTrue(all(ord(c) < 128 for c in ascii_), [c for c in ascii_ if ord(c) >= 128])
        self.assertNotIn("\033", text)                       # 沒開顏色就沒有控制碼
        self.assertIn("\033[1m", self.m.render_live(self.st, 90, color=True))

    def test_compact_when_short(self):
        text = self.m.render_live(self.st, 100, height=18)
        self.assertIn("MACHINES", text)
        self.assertNotIn("\u2500 mac ", text)
        self.assertIn("mac", text)
        self.assertIn("\u2500 mac ", self.m.render_live(self.st, 100, height=200))

    def test_prometheus(self):
        text = self.m.prometheus(self.st)
        self.assertIn('computai_month_cost_usd{source="claude"} 20.0', text)
        self.assertIn('computai_limit_used_percent{source="codex",window="week"} 97.0', text)
        self.assertIn('computai_machine_power_watts{machine="mac"}', text)
        self.assertIn('computai_alerts{kind="idle_model"} 1.0', text)
        for ln in text.splitlines():                          # 每一行都是合法的格式
            self.assertTrue(ln.startswith("#") or re.match(r'^computai_\w+(\{[^}]*\})? -?[0-9.e+]+$', ln), ln)

    def test_label_escaping(self):
        self.assertEqual(self.m._prom_label('a"b\\c\nd'), 'a\\"b\\\\c\\nd')


if __name__ == "__main__":
    unittest.main()


class Clean(unittest.TestCase):
    def test_clean_strings(self):
        m = helpers.load()
        self.assertEqual(m.clean_strings({"a": ["x\x1b[2Jy", 3], "b": None}), {"a": ["x[2Jy", 3], "b": None})


class Web(unittest.TestCase):
    def setUp(self):
        import http.server
        import threading
        self.m = helpers.load()
        self.state = {"lock": threading.Lock(), "state": {"x": "<b>"}, "metrics": "computai_x 1.0\n"}
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self.m.web_handler(self.state, "127.0.0.1", 5))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_port

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def get(self, path, host=None):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", path, headers={"Host": host or "127.0.0.1:%d" % self.port})
        r = c.getresponse()
        body = r.read().decode()
        c.close()
        return r, body

    def test_add_to_home_screen(self):
        import json
        import http.client
        r, body = self.get("/")
        self.assertIn('rel="manifest"', body)
        r, body = self.get("/manifest.webmanifest")
        m = json.loads(body)
        self.assertEqual((m["display"], m["start_url"]), ("standalone", "/"))
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", "/icon-180.png", headers={"Host": "127.0.0.1:%d" % self.port})
        png = c.getresponse().read()
        c.close()
        self.assertTrue(png.startswith(b"\x89PNG"))
        import struct
        self.assertEqual(struct.unpack(">II", png[16:24]), (180, 180))

    def test_every_string_the_page_uses_exists(self):
        import re
        used = set(re.findall(r"\bt\.([a-z][a-z_0-9]*)\b", self.m.WEB_JS)) - {"text"}
        for lang in ("en", "zh"):
            missing = [k for k in used if k not in self.m.UI[lang] and k not in self.m.UI["en"]]
            self.assertEqual(missing, [], lang)

    def test_pages(self):
        r, body = self.get("/")
        self.assertEqual(r.status, 200)
        self.assertIn('src="/app.js"', body)
        self.assertIn("frame-ancestors 'none'", r.getheader("Content-Security-Policy"))
        self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
        r, body = self.get("/app.js")
        self.assertIn("setInterval(tick, 5000)", body)
        self.assertNotIn("innerHTML", body)                 # 資料只用 textContent 放進頁面
        r, body = self.get("/api/state")
        self.assertEqual(body, '{"x": "<b>"}')
        r, body = self.get("/metrics")
        self.assertIn("version=0.0.4", r.getheader("Content-Type"))
        self.assertEqual(self.get("/nope")[0].status, 404)

    def test_old_snapshot_is_flagged_until_the_next_update(self):
        for age, expected in ((3600, "1"), (0, None)):
            self.state["state"] = {"time": int(self.m.now()) - age}
            r, body = self.get("/api/state")
            self.assertEqual(r.status, 200)
            self.assertIn('"time"', body)
            self.assertEqual(r.getheader("X-ComputAI-Stale"), expected)

    def test_old_snapshot_is_flagged_until_the_next_update(self):
        for age, expected in ((3600, "1"), (0, None)):
            self.state["state"] = {"time": int(self.m.now()) - age}
            r, body = self.get("/api/state")
            self.assertEqual(r.status, 200)
            self.assertIn('"time"', body)
            self.assertEqual(r.getheader("X-ComputAI-Stale"), expected)

    def test_first_sample_pending(self):
        self.state["state"] = None
        r, body = self.get("/api/state")
        self.assertEqual((r.status, body), (503, '{"message": "loading"}'))
        _, page = self.get("/")
        self.assertIn('id="connection" role="status"', page)
        self.assertIn("<main hidden>", page)
        self.assertIn("computai --once", page)

    def test_calm_cyber_style(self):
        # docs/DESIGN.md：沒有掃描線、glitch、切角、霓虹光暈；總結列在最上面
        css, html = self.m.WEB_CSS, self.m.WEB_HTML
        for banned in ("glitch", "clip-path", "repeating-linear-gradient", "text-shadow"):
            self.assertNotIn(banned, css + html)
        self.assertLess(html.index('id="verdict"'), html.index('id="tiles"'))

    def test_dns_rebinding_blocked(self):
        self.assertEqual(self.get("/api/state", host="evil.example:8765")[0].status, 403)
        self.assertEqual(self.get("/api/state", host="localhost:8765")[0].status, 200)
        self.assertEqual(self.get("/api/state", host="[::1]:8765")[0].status, 200)


class Report(unittest.TestCase):
    def setUp(self):
        self.sb = helpers.Sandbox()

    def tearDown(self):
        self.sb.close()

    def test_html_report(self):
        env = dict(CLAUDE_CONFIG_DIR=helpers.fixture("claude"), CODEX_HOME=helpers.fixture("codex"),
                   COMPUTAI_FAKE_NOW="1790000000")
        out = os.path.join(self.sb.root, "r.html")
        r = self.sb.run("--report", "--month", "2026-09", "--html", out, **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(out, encoding="utf-8") as f:
            html = f.read()
        self.assertIn("<h1>ComputAI report 2026-09</h1>", html)
        # 9/9 codex、9/10 claude+codex、9/11 claude、9/12 claude：每一段長條都有 hover 提示
        self.assertEqual(html.count("<title>2026-09-"), 5)
        self.assertIn("Est. month-end bill", html)
        self.assertIn("Daily usage value", html)
        self.assertIn("<td>2026-09-01</td>", html)                # 沒用量的日子也在表格裡
        self.assertIn("demo/alpha", html)
        self.assertNotIn("FAKE", html)
        text = self.sb.run("--report", "--month", "2026-09", "--no-sync", **env)
        self.assertIn("by project", text.stdout)
        self.assertIn("Cache efficiency", text.stdout)

    def test_escaping(self):
        m = helpers.load()
        days = [{"day": "2026-09-01", "claude": 1.0, "codex": 0, "cloud": 0, "other": 0}]
        self.assertIn("<title>2026-09-01 claude: $1.00</title>", m._svg_days(days))
        r = {"summary": {"range": {"start": 0, "end": 86400, "label": "<x>"}, "sources": [], "total_cost_usd": 0},
             "days": [], "projects": [{"project": "/a/<script>", "source": "claude", "requests": 1, "cost_usd": 1}],
             "machines": [], "analysis": {"range": {"label": ""}, "forecast": {"projected_usd": 0},
                                          "plans": [], "cache": {"hit_ratio": None, "rewrites": 0, "expired": 0,
                                                                 "wasted_usd": 0, "sessions": []}, "machines": []},
             "limits": []}
        r["local"] = [{"model": "qwen<3>", "machine": "box", "via": "proxy", "prompt": 10, "output": 20, "requests": 1}]
        m.render_analysis = lambda a: "ok"
        html = m.render_report_html(r)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn('<td data-label="Model">qwen&lt;3&gt;</td>', html)
        self.assertIn('<td data-label="Machine">box</td>', html)
        self.assertIn('<td data-label="Counted by">proxy</td>', html)
        self.assertIn("No AI usage recorded for this period", html)


class DefaultAction(unittest.TestCase):
    def test_only_bare_command_goes_live(self):
        m = helpers.load()
        called = []
        m.run_live = lambda *a: called.append("live") or 0
        import sys
        real = (sys.stdout, sys.stdin)
        tty = type("Tty", (), {"isatty": lambda self: True, "write": lambda self, s: None,
                               "flush": lambda self: None})()
        sys.stdout = sys.stdin = tty
        self.addCleanup(lambda: setattr(sys, "stdout", real[0]) or setattr(sys, "stdin", real[1]))
        m.summary = lambda *a, **k: called.append("summary") or {"sources": []}
        m.sync = lambda *a, **k: {}                 # 不讀這台電腦真的 log
        m.ask_plans_once = lambda *a, **k: 0        # 第一次打開的方案問題另外測
        db = m.open_ledger(":memory:")
        try:
            m.run(m.parse_args([]), db)
            self.assertEqual(called, ["live"])
            for argv in (["--month", "2026-09"], ["--by", "project"]):
                called[:] = []
                m.sync = lambda *a, **k: {}
                try:
                    m.run(m.parse_args(argv + ["--no-sync"]), m.open_ledger(":memory:"))
                except Exception:
                    pass
                self.assertNotIn("live", called, argv)
        finally:
            db.close()


class Fits(unittest.TestCase):
    def test_fits(self):
        m = helpers.load()
        f = m.fits({"gpus": [{"vendor": "nvidia", "mem_total": 16376, "mem_used": 2729}]})
        self.assertEqual((f["free_gb"], f["params_b"], f["multi_gpu"]), (13.3, 14, False))
        two = m.fits({"gpus": [{"vendor": "nvidia", "mem_total": 24576, "mem_used": 0}] * 2})
        self.assertEqual((two["params_b"], two["multi_gpu"]), (70, True))   # 兩張 24 GB 合起來放得下 70B
        mac = m.fits({"mem_total": 32768, "mem_used": 20480, "gpus": [{"vendor": "apple", "mem_total": 32768}]})
        self.assertEqual((mac["free_gb"], mac["params_b"]), (9.0, 8))
        self.assertIsNone(m.fits({"gpus": []}))
        for lang in ("en", "zh"):                                          # 數字是 MiB / 1024，單位要寫 GiB
            m.set_lang(lang)
            self.assertIn("13.3 GiB", m.T("fits") % (f["free_gb"], "14B"))
            self.assertIn("0.5 GiB", m.T("fits_none") % 0.5)
        m.set_lang("en")
        self.assertIsNone(m.fits({"gpus": [{"vendor": "nvidia", "mem_total": 16000, "mem_used": 15500}]})["params_b"])


class PerService(unittest.TestCase):
    def test_only_the_busy_service_shows_busy(self):
        sb = helpers.Sandbox()
        old = dict(os.environ)
        try:
            os.environ.update(COMPUTAI_CONFIG_DIR=sb.config, COMPUTAI_DATA_DIR=sb.data, COMPUTAI_FAKE_NOW="1000")
            m = helpers.load()
            db = m.open_ledger()
            svc = lambda kind, port, model, p, g, run: {"kind": kind, "port": port, "running": run,
                                                       "models": [{"name": model, "vram_mb": None}],
                                                       "counters": {model: {"prompt": p, "generation": g}}}
            d = lambda a, b: {"cpu": None, "gpus": [], "services": [svc("llamacpp", 8080, "q8", 10, 10, 0),
                                                                     svc("vllm", 8000, "qwen", a, b, 0)]}
            m.record_sample(db, {"name": "box"}, d(0, 0), 900)
            m.record_sample(db, {"name": "box"}, d(100, 600), 990)
            box = m.latest_samples(db, t=1000)[0]
            by = {x["kind"]: x for x in box["services"]}
            self.assertEqual((by["vllm"]["busy"], by["vllm"]["tok_s"]), (True, 10.0))
            self.assertEqual((by["llamacpp"]["busy"], by["llamacpp"]["tok_s"]), (False, 0.0))
            db.close()
        finally:
            os.environ.clear()
            os.environ.update(old)
            sb.close()


class Hud(unittest.TestCase):
    def setUp(self):
        self.m = helpers.load()
        self.m.set_lang("en")
        self.m.set_style(color=False, theme="cyber")
        self.st = {"machines": [{"machine": "wsl", "ai_active": True, "recent": {"tok_s": 296, "requests": 3},
                                 "gpus": [{"model": "RTX"}]}],
                   "limits": [{"source": "codex", "name": "week", "used_percent": 100.0, "resets_in": 3600,
                               "window_minutes": 10080}],
                   "sources": [{"source": "codex", "tokens": 1000}], "alerts": [], "today_usd": 9.5,
                   "forecast": {}}

    def test_static_summary_only_has_whole_items_in_priority_order(self):
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            full = self.m.ticker(self.st, 400)[2:].split("  \u25c6  ")
            self.assertEqual(len(full), 3)
            for width in range(20, 130):
                line = self.m.ticker(self.st, width)
                self.assertLessEqual(self.m.vlen(line), width)
                got = line[2:].split("  \u25c6  ") if line else []
                self.assertEqual(got, full[:len(got)], (lang, width))      # 不切一半，也不跳過前面的

    def test_boot_reveals_real_checks(self):
        partial = self.m.render_boot(self.st, 80, 30, 2)
        self.assertIn("LEDGER", partial)
        self.assertNotIn("SYSTEM READY", partial)
        done = self.m.render_boot(self.st, 80, 30, 99)
        self.assertIn("GENERATING  RTX", done)
        self.assertIn("DEPLETED", done)
        self.assertIn("ALERT  1 TO CHECK", done)
        self.assertNotIn("SYSTEM READY", done)                  # 有警示就不同時寫就緒
        self.assertIn("linking", self.m.render_boot(None, 80, 30, 0))

    def test_boot_is_ready_only_without_alerts(self):
        calm = dict(self.st, limits=[dict(self.st["limits"][0], used_percent=20.0)])
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            for ascii_ in (False, True):
                self.m.set_style(color=False, ascii_=ascii_, theme="cyber")
                for width in (44, 60, 112):
                    for st, want, no in ((calm, "b_ready", "b_check"), (self.st, "b_check", "b_ready")):
                        page = self.m.render_boot(st, width, 30, 99)
                        self.assertIn(self.m.T(want) % 1 if want == "b_check" else self.m.T(want), page, (lang, width))
                        self.assertNotIn(self.m.T(no).replace("%d", "1"), page, (lang, width))

    def test_boot_flags_early_and_old_limits_in_words_and_colour(self):
        base = dict(self.st["limits"][0], used_percent=42.0, resets_in=7200, age=60, eta_full=None)
        cases = ((dict(base, eta_full=600), "warn", "RUNS OUT EARLY"), (dict(base, age=7 * 3600), "warn", "stale"),
                 (dict(base, age=7 * 3600, eta_full=600), "warn", "stale"), (dict(base, eta_full=9000), "ok", ""), (base, "ok", ""))
        for row, level, word in cases:
            _, state, got = self.m.boot_checks(dict(self.st, limits=[row]))[-1]
            self.assertEqual(got, level, row)
            self.assertIn("58% LEFT", state)
            self.assertEqual(state != "58% LEFT", bool(word))
            self.assertIn(word, state)
        st = dict(self.st, limits=[dict(base, source="claude", name="week:LongModelName", eta_full=600)])
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            for width in (44, 60, 80):
                page = self.m.render_boot(st, width, 30, 99)
                row = next(ln for ln in page.splitlines() if "LIMIT" in ln)
                self.assertIn(self.m.T("h_early") + " \u00b7 58%", row)     # 窄的時候縮名字，不縮狀態
                self.assertTrue(row.rstrip().endswith("\u2502"))
        self.m.set_lang("en")
        self.m.set_style(color=True, theme="cyber")
        early = next(ln for ln in self.m.render_boot(st, 80, 30, 99).splitlines() if "LIMIT" in ln)
        self.assertIn("38;2;251;191;36m", early)
        self.assertNotIn("38;2;74;222;128m", early)
        self.m.set_style(color=False, ascii_=True, theme="cyber")
        early = next(ln for ln in self.m.render_boot(st, 80, 30, 99).splitlines() if "LIMIT" in ln)
        early.encode("ascii")
        self.assertIn("RUNS OUT EARLY | 58% LEFT", early)
