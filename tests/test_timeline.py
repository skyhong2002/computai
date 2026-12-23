import io
import os
import re
import time
import unittest
from unittest import mock

from tests import helpers

DAY = 1790035200 - 1790035200 % 86400   # 某一天的 00:00 UTC
NOW = DAY + 15 * 3600                    # 下午 3 點


def ev(uid, ts, session="s1", source="claude", sub=0, device="", project="/w/alpha", model="claude-opus-5-5", out=1000):
    return {"source": source, "uid": uid, "ts": ts, "session": session, "subagent": sub, "device": device,
            "project": project, "model": model, "output": out}


class Timeline(unittest.TestCase):
    def setUp(self):
        self.sb = helpers.Sandbox()
        self.old = dict(os.environ)
        os.environ.update(self.sb.env(TZ="UTC", COMPUTAI_FAKE_NOW=str(NOW)))
        if hasattr(time, "tzset"):
            time.tzset()
        self.m = helpers.load()
        self.m.set_lang("en")
        self.m.set_style(False, False)
        self.db = self.m.open_ledger()
        rows = [ev("y1", DAY - 600)]                                           # 昨天 23:50 開始的 session
        rows += [ev("a%d" % i, DAY + 600 + i * 120) for i in range(10)]        # 00:10 起連續 20 分鐘
        rows += [ev("a-late", DAY + 3600)]                                     # 空等 22 分鐘後又來一個
        rows += [ev("sub%d" % i, DAY + 900 + i * 60, sub=1, out=500) for i in range(5)]   # subagent
        rows += [ev("b%d" % i, DAY + 14 * 3600 + i * 60, session="s2", source="codex", project="/w/beta",
                    model="gpt-5.5", out=3000) for i in range(30)]               # 14:00 另一台電腦上的 Codex
        for r in rows[-30:]:
            r["device"] = "dev-laptop"
        rows += [ev("c%d" % i, DAY + 14 * 3600 + 300 + i * 60, session="s3", out=2000) for i in range(10)]
        rows += [{"source": "local", "uid": "l%d" % i, "ts": DAY + 14 * 3600 + i * 90, "project": "gpubox",
                  "model": "qwen3:8b", "session": "proxy", "output": 400} for i in range(8)]
        self.m.add_usage(self.db, rows)
        self.m.note_device(self.db, "dev-laptop", name="laptop", seen=NOW)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        os.environ.clear()
        os.environ.update(self.old)
        if hasattr(time, "tzset"):
            time.tzset()
        self.sb.close()

    def test_rows_and_moments(self):
        tl = self.m.timeline_data(self.db, prices={})
        labels = [(r["source"], r["label"], r["subagent"], r["continued"]) for r in tl["rows"]]
        self.assertEqual(labels[0], ("claude", "alpha", False, True))         # 跨午夜：標成從昨天接續
        self.assertEqual(labels[1][:3], ("claude", "alpha", True))              # subagent 掛在主 session 底下
        self.assertIn(("codex", "beta@laptop", False, False), labels)          # 別台電腦
        self.assertIn(("local", "qwen3:8b@gpubox", False, False), labels)       # 本地模型、機器
        self.assertNotIn(DAY - 600, [ts for r in tl["rows"] for ts, _ in r["events"]])   # 昨天的請求不畫
        st = tl["stats"]
        self.assertEqual(st["source_seconds"]["local"], 630)
        self.assertEqual(sum(st["source_seconds"].values()), st["agent_seconds"])
        self.assertEqual(st["peak"], 3)                                         # 14:05 左右 codex、claude、本地同時
        self.assertEqual(st["longest"]["seconds"], 29 * 60)                    # codex 的 30 分鐘
        self.assertEqual(st["idle"], {"seconds": 3600 - (600 + 9 * 120), "start": DAY + 600 + 9 * 120})

    def test_narrow_terminal(self):
        tl = self.m.timeline_data(self.db, prices={})
        for width in (60, 80, 100, 145, 160):
            lines = self.m.render_timeline(tl, width)
            self.assertTrue(all(self.m.vlen(ln) <= width for ln in lines), (width, [ln for ln in lines if self.m.vlen(ln) > width]))
        text = "\n".join(self.m.render_timeline(tl, 60))
        self.assertIn("Accumulated today", text)
        self.assertIn("subagents", text)
        self.assertIn("longest wait: 32m from 00:28", text)
        self.assertIn("\u21b6Claude 1 · alpha", text)                              # 從昨天接續的記號

    def test_short_samples_do_not_round_to_zero_or_display_future_end(self):
        st = {"agent_seconds": 60, "source_seconds": {"local": 60}}
        self.assertIn("local inference 1m", self.m.timeline_summary(st))
        tl = self.m.timeline_data(self.db, prices={})
        t = tl["rows"][0]["segments"][0][0]
        tl["rows"] = [dict(tl["rows"][0], segments=[(t, t + 60)])]
        tl["start"], tl["end"] = t - 60, t + 3600
        self.assertIn("–now", self.m.render_timeline_svg(tl, t=t))
        self.assertIn("–now", "\n".join(self.m.render_timeline(tl, 100, t=t)))

    def test_segments_gaps_and_height(self):
        tl = self.m.timeline_data(self.db, prices={})
        text = "\n".join(self.m.render_timeline(tl, 145))
        self.assertIn("▇", text)
        self.assertIn("·", text)
        self.assertIn("00:10–01:01", text)
        self.assertIn("ACTIVE / TOKENS", text)
        self.assertIn("local inference 0.2h", text)
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            for width in (60, 80, 100, 145):
                for height in (15, 22, 30, 40):
                    with self.subTest(lang=lang, width=width, height=height):
                        lines = self.m.render_timeline(tl, width, height)
                        self.assertLessEqual(len(lines), height)
                        self.assertTrue(all(self.m.vlen(ln) <= width for ln in lines))

    def one_row(self, segments, width=108):
        """只有一列、06:00–16:00 的時間軸：回傳（圖例, 那一列的圖, 一格幾秒）。"""
        a = DAY + 6 * 3600
        segs = [(a + x, a + y) for x, y in segments]
        row = {"key": "k", "source": "claude", "label": "x", "device": "", "subagent": False, "parent": None, "tokens": 10,
               "cost_usd": 0, "continued": False, "segments": segs, "events": [(a, 5), (a + 36000, 5)]}
        tl = {"start": DAY, "end": DAY + 86400, "rows": [row], "stats": self.m.timeline_stats([row], DAY, DAY + 86400)}
        lines = self.m.render_timeline(tl, width, t=a + 36000)
        lw = min(30, max(16, self.m.vlen("Claude 1 · x")), width // 3)
        bw = width - lw - (16 if width >= 90 else 7) - 4
        bar = next(ln for ln in lines if ln.startswith(" Claude 1"))[lw + 2:lw + 2 + bw]
        return lines, bar, 36000.0 / bw

    def test_cell_height_shows_the_active_share(self):
        _, _, cell = self.one_row([(0, 60)])
        low, mid, high = "▂", "▄", "▇"
        for share, glyph in ((0.05, low), (0.24, low), (0.26, mid), (0.74, mid), (0.76, high), (1.0, high)):
            _, bar, _ = self.one_row([(3 * cell, (3 + share) * cell)])
            self.assertEqual(bar[3], glyph, share)
            self.assertEqual(sum(bar.count(g) for g in (low, mid, high)), 1, share)
        # 同一格裡的幾段會加起來；一段橫跨三格時，頭尾各依自己的比例
        self.assertEqual(self.one_row([(3 * cell, 3.2 * cell), (3.5 * cell, 3.7 * cell)])[1][3], mid)
        self.assertEqual(self.one_row([(3.9 * cell, 5.5 * cell)])[1][3:6], low + high + mid)

    def test_isolated_minutes_do_not_look_like_continuous_work(self):
        sparse = [(i * 1500 + 30, i * 1500 + 90) for i in range(23)]         # 十小時裡零星的 23 分鐘
        lines, bar, _ = self.one_row(sparse)
        self.assertNotIn("▇", bar)
        self.assertNotIn("▄", bar)
        self.assertIn(" 23m ", "\n".join(lines))                             # 量到的時間不變
        dense = self.one_row([(0, 36000)])[1]
        self.assertEqual(set(dense), {"▇"})

    def test_legend_states_the_scale_and_matches_the_glyphs(self):
        for lang in ("en", "zh"):
            self.m.set_lang(lang)
            for width in (56, 68, 108, 156):
                lines, _, cell = self.one_row([(0, 60)], width)
                text = "\n".join(lines[:5])
                minutes = ("%.0fm" if cell >= 600 else "%.1fm") % (cell / 60)
                self.assertIn("≈ " + minutes, text)
                for word in ("▂ <25%", "▄ 25–75%", "▇ >75%", "┃", "│", "·", "↶"):
                    self.assertIn(word, text, (lang, width))
                self.assertTrue(all(self.m.vlen(ln) <= width for ln in lines))

    def test_legend_names_the_tick_spacing_that_is_drawn(self):
        seen = set()
        base = self.m.timeline_data(self.db, prices={})
        for hours in (4, 10, 24):
            tl = dict(base, rows=[dict(base["rows"][0], events=[(DAY, 1), (DAY + hours * 3600, 1)])])
            a, b = self.m.timeline_window(tl, DAY)
            for lang, unit in (("en", "every %dh"), ("zh", "每 %d 小時")):
                self.m.set_lang(lang)
                for ascii_ in (False, True):
                    self.m.set_style(False, ascii_)
                    for width in (56, 68, 108, 156):
                        lines = self.m.render_timeline(tl, width, t=DAY)
                        axis = next(ln for ln in lines if self.m.T("tl_session") in ln)
                        marks = [int(x) for x in re.findall(r"(\d\d):00", axis)]
                        step = marks[1] - marks[0]                          # 從畫出來的刻度量，不是從程式算
                        seen.add(step)
                        self.assertIn(("| " if ascii_ else "│ ") + unit % step + " ", "\n".join(lines[:6]), (hours, lang, width))
                self.m.set_style(False, False)
                for width in (640, 800):
                    svg = self.m.render_timeline_svg(tl, t=DAY, width=width)
                    marks = [int(x) for x in re.findall(r'text-anchor="middle">(\d\d):00<', svg)]
                    text = "".join(re.findall(r"<text[^>]*>([^<]*)</text>", svg))
                    self.assertIn("│" + (unit % (marks[1] - marks[0])).replace(" ", ""), text.replace(" ", ""), (hours, lang, width))
        self.assertGreater(len(seen), 2)

    def test_ascii_timeline_has_its_own_legend_and_no_other_characters(self):
        self.m.set_style(False, True)
        tl = self.m.timeline_data(self.db, prices={})
        for width in (56, 108):
            lines = self.m.render_timeline(tl, width)
            text = "\n".join(lines)
            text.encode("ascii")
            self.assertIn("- <25%  = 25-75%  # >75%", text)
            self.assertIn("! now", text)
            self.assertTrue(all(self.m.vlen(ln) <= width for ln in lines))

    def test_window_stays_in_day(self):
        tl = self.m.timeline_data(self.db, prices={})
        tl["rows"] = [dict(tl["rows"][0], events=[(tl["end"] - 60, 1)])]
        self.assertEqual(self.m.timeline_window(tl, tl["end"] - 30), (tl["end"] - 3600, tl["end"]))

    def test_svg_has_no_project_or_machine_names(self):
        svg = self.m.render_timeline_svg(self.m.timeline_data(self.db, prices={}))
        self.assertTrue(svg.startswith("<svg"))
        __import__("xml.etree.ElementTree").etree.ElementTree.fromstring(svg)   # 是合法的 XML
        for name in ("alpha", "beta", "laptop", "gpubox", "/w/"):
            self.assertNotIn(name, svg)
        self.assertIn("━ activity", svg)                       # SVG 依實際長度畫，圖例不變
        self.assertIn("Claude 1", svg)
        self.assertIn("qwen3:8b", svg)
        self.assertIn("ACTIVE / TOKENS", svg)
        root = __import__("xml.etree.ElementTree").etree.ElementTree.fromstring(svg)
        self.assertEqual(root.get("role"), "img")
        text = root.findall("{*}text")
        label = next(t for t in text if t.text == "ACTIVE / TOKENS")
        ticks = [int(t.get("y")) for t in text if t.get("text-anchor") == "middle"]
        self.assertGreaterEqual(min(ticks) - int(label.get("y")), 26)
        self.assertNotIn("opacity=", svg)
        for width in (640, 800):
            for dark in (True, False):
                __import__("xml.etree.ElementTree").etree.ElementTree.fromstring(self.m.render_timeline_svg(self.m.timeline_data(self.db, prices={}), width=width, dark=dark))

    def test_tab_in_live_view(self):
        st = self.m.dashboard_state(self.db)
        text = self.m.render_live(st, 60, theme_name="cyber", height=30, view="timeline")
        self.assertIn("TIMELINE", text)
        self.assertTrue(all(self.m.vlen(ln) <= 60 for ln in text.splitlines()))
        self.assertLessEqual(len(text.splitlines()), 30)

    def test_cli_keeps_color_codes_and_sanitizes_labels(self):
        tl = self.m.timeline_data(self.db, prices={})
        tl["rows"][0]["label"] = "alpha\x1b[2J\x07"
        args = self.m.parse_args(["--timeline", "--no-sync", "--lang", "zh"])
        for color in (True, False):
            with self.subTest(color=color):
                out = io.StringIO()
                with mock.patch.object(self.m, "timeline_data", return_value=tl), \
                        mock.patch.object(self.m, "use_color", return_value=color), \
                        mock.patch.object(self.m, "can_draw_blocks", return_value=True), \
                        mock.patch.object(self.m.shutil, "get_terminal_size", return_value=os.terminal_size((80, 40))), \
                        mock.patch("sys.stdout", out):
                    self.assertEqual(self.m.run(args, self.db), 0)
                text = out.getvalue()
                self.assertIn("今日累計", text)
                self.assertNotIn("\x1b[2J", text)
                self.assertNotIn("\x07", text)
                self.assertEqual("\x1b[" in text, color)
                plain = re.sub(r"\x1b\[[0-9;]*m", "", text)
                self.assertNotIn("[38;", plain)
                self.assertNotIn("[1m", plain)
                self.assertNotIn("[0m", plain)
                self.assertTrue(all(self.m.vlen(line) <= 80 for line in text.splitlines()))


if __name__ == "__main__":
    unittest.main()
