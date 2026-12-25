import os
import unittest

from tests import helpers


class Paint(unittest.TestCase):
    def setUp(self):
        self.m = helpers.load()
        self.m.set_style(theme="classic")

    def test_no_color_means_no_escape_codes(self):
        m = self.m
        m.set_style(color=False)
        out = m.gradbar(50, 10) + m.spark([0, 50, 100], 6) + "".join(m.panel("T", "r", ["x"], 20, 80))
        self.assertNotIn("\033", out)
        self.assertEqual(m.gradbar(50, 10), "▕" + "█" * 5 + "░" * 5 + "▏")

    def test_cyber_theme(self):
        m = self.m
        m.set_style(color=False, theme="cyber")
        self.assertEqual(m.heat(0), m.heat(100))                    # 沒有熱度漸層，一律品牌青
        self.assertEqual(m.gradbar(50, 4), "\u2588\u2588\u2591\u2591")          # 沒顏色時用 █ ░，比例看得出來
        m.set_style(color=True, theme="cyber")
        self.assertEqual(m.gradbar(50, 4).count("\u2586"), 4)                 # 有顏色：▆ 粗長條
        m.set_style(color=False, theme="cyber")
        self.assertEqual(m.limit_level(42), "brand")
        self.assertEqual(m.limit_level(85), "warn")
        self.assertEqual(m.limit_level(100), "fail")
        self.assertEqual(m.temp_color(70), m.MAG)
        self.assertEqual(m.temp_color(92), m.RED)
        rows = m.panel("NODE", "x", ["a"], 20, foot="SSH")
        self.assertTrue(rows[0].startswith("\u256d") and " NODE " in rows[0])  # 圓角細框，標題在上框線
        self.assertIn("SSH", rows[-2])                                 # 來源列在最下面
        self.assertTrue(rows[-1].startswith("\u2570"))
        self.assertTrue(all(m.vlen(r) == 20 for r in rows))
        self.assertEqual(m.badge("fail", "ALERT"), "[ALERT]")         # 沒有顏色時用方括號
        m.set_style(theme="classic")

    def test_heat_endpoints(self):
        self.assertEqual(self.m.heat(0), (46, 204, 113))
        self.assertEqual(self.m.heat(100), (231, 76, 60))

    def test_spark_scaling_and_padding(self):
        m = self.m
        m.set_style(color=False)
        self.assertEqual(m.spark([0, 100], 4), "··▁█")
        self.assertEqual(m.spark([150], 1, top=300), "▅")
        self.assertEqual(m.spark([], 3), "···")

    def test_relative_spark_is_single_colour_and_flat_in_the_middle(self):
        m = self.m
        m.set_style(color=False)
        self.assertEqual(m.spark([5, 5, 5], 3, relative=True), "\u2585" * 3)
        self.assertEqual(m.spark([10, 20], 2, relative=True)[-1], "\u2588")
        m.set_style(color=True)
        out = m.spark([1, 2, 3], 3, color=(1, 2, 3), relative=True)
        self.assertEqual(out.count("38;2;1;2;3m"), 3)
        m.set_style()

    def test_panel_width_and_clip_keep_colors_intact(self):
        m = self.m
        m.set_style(color=True)
        rows = m.panel("NODE", "right side", ["a" * 50, m.rgb((1, 2, 3), "專案" * 20)], 30, 50)
        self.assertTrue(all(m.vlen(r) == 30 for r in rows))
        self.assertTrue(rows[2].count("\033[") % 2 == 0)

    def test_ascii_mode(self):
        m = self.m
        m.set_style(color=False, ascii_=True)
        out = "".join(m.panel("T", "", [m.gradbar(30, 4), m.spark([10, 90], 2)], 16))
        self.assertTrue(all(ord(c) < 128 for c in out))
        m.set_style()


if __name__ == "__main__":
    unittest.main()


class HtmlThemes(unittest.TestCase):
    def test_report_and_recap_follow_theme(self):
        m = helpers.load()
        r = {"year": 2026, "tokens": 1, "api_equivalent_usd": 1.0, "value_ratio": None, "active_days": 1,
             "longest_streak": 1, "busiest_day": None, "top_models": []}
        self.assertIn('<body class="cyber">', m.render_recap_html(r, "cyber"))
        self.assertNotIn('class="cyber"', m.render_recap_html(r, "classic"))
        self.assertIn("--s1:#00a3bf", m.REPORT_CSS)                 # 驗證過的霓虹配色


class Wrap(unittest.TestCase):
    def test_wrap(self):
        m = helpers.load()
        self.assertEqual(m.wrap("one two three four", 9), ["one two", "three", "four"])
        lines = m.wrap("對話暫停超過五分鐘後下一則訊息會重新送", 10)
        self.assertTrue(all(m.vlen(x) <= 10 for x in lines))
        self.assertEqual("".join(lines), "對話暫停超過五分鐘後下一則訊息會重新送")
        self.assertEqual(m.wrap("", 5), [""])
        self.assertEqual(m.wrap("重置於3d0h後", 8), ["重置於", "3d0h後"])
        self.assertEqual(m.wrap("尚餘11h50m", 6), ["尚餘", "11h50m"])
        self.assertTrue(all(m.vlen(line) <= 4 for line in m.wrap("還有11h50m", 4)))


class WrapColored(unittest.TestCase):
    def test_colors_stay_on_their_words_across_lines(self):
        m = helpers.load()
        m.set_style(color=True, theme="cyber")
        self.addCleanup(m.set_style)
        text = "pay about " + m.bold("$300.00 total") + " this month"
        rows = m.wrap_colored(text, 18, "  ")
        self.assertEqual([m.ANSI.sub("", r) for r in rows], m.wrap(m.ANSI.sub("", text), 18, "  "))
        self.assertIn("\033[1m$300.00", rows[0])
        self.assertTrue(rows[0].endswith("\033[0m"))
        self.assertTrue(rows[1].startswith("  \033[1mtotal\033[0m"))
        self.assertEqual(m.wrap_colored("", 10), [""])


class HudPrimitives(unittest.TestCase):
    def setUp(self):
        self.m = helpers.load()
        self.m.set_style(color=False, theme="cyber")

    def test_bigtext(self):
        rows = self.m.bigtext("10%")
        self.assertEqual(len(rows), 3)
        self.assertEqual(len({len(r) for r in rows}), 1)                  # 三列一樣寬
        self.assertEqual(len(rows[0]), 3 * 4 - 1)                          # 每字 3 欄 + 1 格間距
        self.assertEqual(self.m.bigtext("8"), ["█▀█", "█▀█", "▀▀▀"])

    def test_big_num_draws_only_digits_and_keeps_signs_as_text(self):
        blocks = "\u2580\u2584\u2588 "
        for text, unit in (("36%", "LEFT"), ("$9.38", ""), ("431", "W")):
            rows = self.m.big_num(text, unit)
            self.assertEqual(len(rows), 4)
            self.assertEqual(rows[0].startswith("$ "), text.startswith("$"))
            tail = " ".join(x for x in ("%" if text.endswith("%") else "", unit) if x)
            self.assertTrue(rows[-1].endswith(tail))
            left = rows[0].lstrip("$") + rows[1] + rows[2] + rows[-1][:len(rows[-1]) - len(tail)]
            self.assertEqual(set(left) - set(blocks), set())
        digits = [tuple(self.m.bigtext7(d)) for d in "0123456789"]
        self.assertEqual(len(set(digits)), 10)
        self.assertNotIn("\u2584\u2580", digits[0][1] + digits[0][2])            # 0 中間是空的，不會看成 8
        self.m.set_style(color=False, ascii_=True, theme="cyber")
        self.assertEqual(self.m.big_num("36%", "LEFT"), ["36% LEFT"])
        self.m.set_style(color=False, theme="cyber")

    def test_dial_number_never_touches_the_arc(self):
        for cols, rows, values in ((16, 8, (0, 7, 50, 99, 100, 410)), (22, 10, (0, 88, 333, 1200))):
            for value in values:
                lines = self.m.labeled_dial(1.0, cols, rows, None, value, "WATT")
                self.assertEqual({len(ln) for ln in lines}, {cols})
                blocks = "\u2580\u2584\u2588"
                for ln in lines:
                    spots = [i for i, ch in enumerate(ln) if ch in blocks]
                    if spots:
                        for ch in (ln[spots[0] - 1], ln[spots[-1] + 1]):      # 旁邊是空的，或只有弧邊的一個點
                            dots = bin(ord(ch) - 0x2800).count("1") if "\u2800" <= ch <= "\u28ff" else 0
                            self.assertLessEqual(dots, 1, (cols, value))
                if not any(ch in blocks for ln in lines for ch in ln):    # 位數太多：改用一般文字寫，數字還在
                    self.assertIn("%d WATT" % value, lines[-1])

    def test_braille(self):
        self.assertEqual(self.m.braille([0, 100], 1, 100), ["⢸"])     # 左邊空、右邊滿
        self.assertEqual(self.m.braille([100, 100], 1, 100, rows=2), ["⣿", "⣿"])
        self.assertEqual(self.m.braille([], 3, 100), ["⠀" * 3])


class LiveViewport(unittest.TestCase):
    def test_scroll_preserves_tabs_and_reaches_last_row(self):
        m = helpers.load()
        m.set_style(theme="cyber")
        data = "header\ntabs\n" + "".join("row %s\n" % i for i in range(20)) + "old footer"
        first, top = m.live_viewport(data, 72, 10)
        last, end = m.live_viewport(data, 72, 10, 100)
        self.assertEqual((top, end), (0, 14))
        self.assertEqual(first.splitlines()[2], "row 0")
        self.assertEqual(last.splitlines()[:2], ["header", "tabs"])
        self.assertEqual(last.splitlines()[-2], "row 19")
        self.assertIn("j/k", last.splitlines()[-1])
        self.assertEqual(m.live_viewport(data, 72, 40, end), (data, 0))

    def test_scrolling_footer_says_what_the_digits_do(self):
        m = helpers.load()
        self.addCleanup(m.set_lang, "en")
        self.addCleanup(m.set_style)
        data = "header\ntabs\n" + "".join("row %s\n" % i for i in range(130)) + "old footer"
        for lang, tabs, quit_ in (("en", "1-6 switch tabs", "q quit"), ("zh", "1-6 切換分頁", "q 離開")):
            m.set_lang(lang)
            for ascii_ in (False, True):
                m.set_style(theme="cyber", ascii_=ascii_)
                for cols in (60, 72, 112):
                    for offset in (0, 100):
                        foot = m.live_viewport(data, cols, 24, offset)[0].splitlines()[-1]
                        for word in (tabs, "j/k", quit_):
                            self.assertIn(word, foot, (lang, cols))
                        self.assertLessEqual(m.vlen(foot), cols)
                        if cols >= 72:
                            self.assertIn("g/G", foot)
                        if ascii_ and lang == "en":
                            foot.encode("ascii")
        m.set_lang("en")
        m.set_style(theme="classic")                    # classic 沒有分頁，不提數字鍵
        self.assertNotIn("1-6", m.live_viewport(data, 112, 24)[0].splitlines()[-1])

    def test_tight_panel_moves_the_source_into_the_border(self):
        m = helpers.load()
        self.addCleanup(m.set_style)
        m.set_style(theme="cyber")
        full, tight = (m.mpanel("T", ["a"], 30, foot="SSH", tight=x) for x in (False, True))
        self.assertEqual(len(full) - len(tight), 2)
        self.assertIn(" SSH ", tight[-1])
        self.assertTrue(tight[-1].startswith("\u2570") and tight[-1].endswith("\u256f"))
        self.assertEqual({m.vlen(x) for x in tight}, {30})
        self.assertIn("x" * 40, "\n".join(m.mpanel("T", ["a"], 44, foot="x" * 40, tight=True)))   # 太長就用原本的來源列

    def test_classic_scroll_respects_short_and_narrow_terminals(self):
        m = helpers.load()
        m.set_style(theme="classic", ascii_=True)
        data = "long line\n" * 8 + "footer"
        for height in (2, 3, 4, 8):
            page, _ = m.live_viewport(data, 6, height, 2)
            self.assertLessEqual(len(page.splitlines()), height - 1)
            self.assertTrue(all(m.vlen(line) <= 6 for line in page.splitlines()))

    def screen(self, data, cols, rows):
        """最小的終端機：寫滿一列後游標停在最後一欄（xterm 的行為），EL 從游標那格開始清。"""
        import re
        grid, x, y = [["?"] * cols for _ in range(rows)], 0, 0
        for seq, ch in re.findall(r"(\033\[[0-9;?]*[A-Za-z])|([\s\S])", data):
            if seq == "\033[H":
                x = y = 0
            elif seq == "\033[K":
                grid[y][min(x, cols - 1):] = [" "] * (cols - min(x, cols - 1))
            elif seq == "\033[J":
                for r in range(y, rows):
                    grid[r] = [" "] * cols
            elif ch == "\n":
                x, y = 0, y + 1
            elif ch:
                self.assertLess(x, cols, "line wraps")
                grid[y][x] = ch
                x += 1
        return ["".join(r) for r in grid]

    def test_full_width_rows_keep_their_right_border(self):
        m = helpers.load()
        self.addCleanup(m.set_style)
        for color in (False, True):
            m.set_style(color=color, theme="cyber")
            box = m.mpanel("T", ["x" * 90, "short"], 40, "R", "foot")
            text = "\n".join(box + ["keys"])
            got = self.screen(m.live_frame(text, 40, 12), 40, 12)
            self.assertEqual("".join(r[-1] for r in got[:len(box)]), "\u256e\u2502\u2502\u2524\u2502\u256f")
            self.assertEqual(got[len(box)], "keys".ljust(40))              # 短的列清掉上一格的字
            self.assertEqual(set("".join(got[len(box) + 1:])), {" "})
        self.screen(m.live_frame("y" * 90, 40, 5), 40, 5)                   # 太寬的列先裁掉，不會折行

    @unittest.skipIf(__import__("os").name == "nt", "POSIX terminal")
    def test_live_turns_autowrap_off_and_restores_it(self):
        import io
        from unittest.mock import patch
        m = helpers.load()
        m.Updater = lambda **kw: type("Feed", (), {"stop": __import__("threading").Event(), "run": lambda *a: None})()
        m.read_key = lambda timeout: "q"
        out = io.StringIO()
        with patch("sys.stdout", out), patch("sys.stdin", io.StringIO()):
            self.assertEqual(m.run_live(5, 60, intro=False), 0)
        text = out.getvalue()
        self.assertLess(text.index("\033[?7l"), text.index("\033[H"))
        self.assertGreater(text.index("\033[?7h"), text.rindex("\033[H"))

    @unittest.skipIf(os.name == "nt", "POSIX pty")
    def test_function_keys_never_leak_digits_or_letters(self):
        import pty
        import tty
        from unittest.mock import patch
        m = helpers.load()
        master, slave = pty.openpty()
        tty.setcbreak(slave)
        with os.fdopen(slave) as stdin, patch.object(m.sys, "stdin", stdin):
            def keys(data):
                os.write(master, data)
                out = []
                while True:
                    k = m.read_key(0.1)
                    if not k:
                        return "".join(out)
                    out.append(k)
            for data, want in ((b"\x1b[6~", "f"), (b"\x1b[5~", "b"), (b"\x1b[A\x1b[B\x1bOA\x1bOB", "kjkj"),
                               (b"\x1b[H\x1b[F\x1b[1~\x1b[4~\x1bOH\x1bOF", "gGgGgG"),
                               (b"\x1b[3~\x1b[2~\x1b[15~\x1b[1;5C\x1b[[E\x1bOP", "\x1b" * 6),      # Del、Ins、F5、Ctrl-→、F1
                               (b"\x1b[6~3\tq", "f3\tq"), (b"123456jkfbgG\t q", "123456jkfbgG\t q"),
                               (b"\x1b", "\x1b"), (b"\x1b2", "2"), (b"\x1b\x1b[5~1", "b1"), (b"\x1b[5", "\x1b")):
                self.assertEqual(keys(data), want, data)
        os.close(master)

    def test_windows_function_keys(self):
        import types
        from unittest.mock import patch
        m = helpers.load()
        def keys(text):
            queue = list(text)
            fake = types.SimpleNamespace(kbhit=lambda: bool(queue), getwch=lambda: queue.pop(0))
            with patch.dict("sys.modules", msvcrt=fake), patch.object(m.os, "name", "nt"):
                return [m.read_key(0.05) for _ in range(6)]
        self.assertEqual(keys("\xe0Q\xe0I\xe0H\xe0P\0;q"), ["f", "b", "k", "j", "\x1b", "q"])
        self.assertEqual(keys("\xe0"), ["\xe0"] + [""] * 5)

    @unittest.skipIf(__import__("os").name == "nt", "POSIX terminal")
    def test_burst_of_keys_is_consumed_without_waiting_for_another_key(self):
        import os
        import pty
        import tty
        from unittest.mock import patch
        m = helpers.load()
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        tty.setcbreak(slave)
        with os.fdopen(slave) as stream, patch("sys.stdin", stream):
            os.write(master, b"jjjk")
            self.assertEqual([m.read_key(0.2) for _ in range(4)], list("jjjk"))
