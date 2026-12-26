import json
import os
import subprocess
import sys
import unittest

from tests import helpers

NOW = 1790000000  # 2026-09-21 14:13:20 UTC


class Line(unittest.TestCase):
    def setUp(self):
        self.sb = helpers.Sandbox()
        self.env = dict(COMPUTAI_FAKE_NOW=NOW, CLAUDE_CONFIG_DIR=helpers.fixture("claude"),
                        CODEX_HOME=helpers.fixture("codex"))

    def tearDown(self):
        self.sb.close()

    def statusline(self, name):
        with open(helpers.fixture("statusline", name)) as f:
            return subprocess.run([sys.executable, helpers.SCRIPT, "--statusline"], stdin=f,
                                  env=self.sb.env(**self.env), capture_output=True, text=True,
                                  encoding="utf-8", timeout=60)

    def test_line_without_claude_limits(self):
        r = self.sb.run("--line", **self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        # 5 小時視窗在 NOW 之前就重置了（0%），每週視窗最後一筆是 10%
        self.assertEqual(r.stdout.strip(), "Codex week 90% left (seen 11d14h ago)｜API value today $0.00")

    def test_statusline_records_claude_limits(self):
        r = self.statusline("max.json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("Claude 5h 58% left｜"), r.stdout)
        # 之後單純的 --line 也看得到 Claude 的額度
        d = json.loads(self.sb.run("--line", "--json", **self.env).stdout)
        claude = [p for p in d["limits"] if p["source"] == "claude"][0]
        self.assertEqual((claude["used_percent"], claude["window"], claude["resets_in"]), (42.4, "5h", 3600))

    def test_statusline_without_limits(self):
        r = self.statusline("no-limits.json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Claude", r.stdout)

    def test_earlier_exhaustion_wins_over_a_higher_used_percentage(self):
        from unittest.mock import patch
        m = helpers.load()
        normal = dict(source="claude", name="5h", used_percent=45, resets_in=7200, stale=False)
        urgent = dict(normal, name="week", used_percent=42, resets_in=345600, eta_full=172800)
        with patch.object(m, "current_limits", return_value=[normal, urgent]), patch.object(m, "summary", return_value={"total_cost_usd": 0}):
            line = m.render_line(m.line_parts(None))
        self.assertIn("Claude week 58% left", line)
        self.assertIn("2d0h", line)
        self.assertIn("week", m.render_limits([normal, urgent]).splitlines()[1])

    def test_used_direction_is_explicit(self):
        m = helpers.load()
        m._limit_view = "used"
        info = {"limits": [{"label": "Codex", "used_percent": 64, "resets_in": 200}], "today_usd": 0}
        self.assertIn("Codex 64% used", m.render_line(info))

    def test_high_usage_shows_countdown(self):
        m = helpers.load()
        info = {"limits": [{"label": "Codex", "used_percent": 97.0, "resets_in": 7200}], "today_usd": 123.4}
        self.assertEqual(m.render_line(info, " | "), "Codex 3% left (2h00m) | API value today $123.40")

    def test_command_line_follows_the_used_or_left_setting(self):
        os.makedirs(self.sb.config, exist_ok=True)
        for view, want in (("used", "10% used"), ("left", "90% left")):
            with open(os.path.join(self.sb.config, "config.ini"), "w") as f:
                f.write("[general]\nlimits = %s\n" % view)
            for flag in ("--line", "--summary"):
                self.assertIn(want, self.sb.run(flag, **self.env).stdout, (view, flag))

    def test_today_is_labelled_as_api_value_and_keeps_cents(self):
        m = helpers.load()
        for lang, word in (("en", "API value today "), ("zh", "今天 API 等值 ")):
            m.set_lang(lang)
            for usd, text in ((0, "$0.00"), (9.38, "$9.38"), (99.999, "$100.00"), (1234.5, "$1,234.50")):
                self.assertEqual(m.render_line({"limits": [], "today_usd": usd}), word + text)
        self.assertEqual(json.loads(self.sb.run("--line", "--json", **self.env).stdout)["today_usd"], 0)     # JSON 還是數字


if __name__ == "__main__":
    unittest.main()
