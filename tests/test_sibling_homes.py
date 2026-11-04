import os
import shutil
import tempfile
import unittest

from tests import helpers


class SiblingHomes(unittest.TestCase):
    """沒設 CLAUDE_CONFIG_DIR／CODEX_HOME 時（例如遠端 pull），也要讀到 ~/.claude-proxy 這類帳號資料夾。"""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.old = dict(os.environ)
        for k in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
            os.environ.pop(k, None)
        os.environ["HOME"] = self.home
        os.environ["USERPROFILE"] = self.home
        self.m = helpers.load()

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        shutil.rmtree(self.home, ignore_errors=True)

    def mk(self, *parts):
        p = os.path.join(self.home, *parts)
        os.makedirs(p)
        return p

    def test_claude_reads_sibling_account_folders(self):
        self.mk(".claude", "projects")
        self.mk(".claude-proxy", "projects")
        self.mk(".claude-nycu")
        self.mk(".claudette", "projects")   # 不是 .claude- 開頭，不算
        open(os.path.join(self.home, ".claude-notes"), "w").close()   # 檔案不算
        names = [os.path.basename(h) for h in self.m.claude_homes()]
        self.assertEqual(names, [".claude", "claude", ".claude-nycu", ".claude-proxy"])
        self.assertEqual([os.path.basename(os.path.dirname(r)) for r in self.m.claude_roots()],
                         [".claude", ".claude-proxy"])

    def test_codex_keeps_default_first(self):
        self.mk(".codex-proxy", "sessions")
        homes = self.m.codex_homes()
        self.assertEqual([os.path.basename(h) for h in homes], [".codex", ".codex-proxy"])
        self.assertEqual(self.m.codex_home(), os.path.join(self.home, ".codex"))

    def test_link_to_same_folder_counted_once(self):
        if not hasattr(os, "symlink"):
            self.skipTest("no symlinks")
        self.mk(".codex", "sessions")
        try:
            os.symlink(os.path.join(self.home, ".codex"), os.path.join(self.home, ".codex-link"))
        except OSError:
            self.skipTest("cannot create symlinks here")
        self.assertEqual([os.path.basename(h) for h in self.m.codex_homes()], [".codex"])

    def test_env_list_still_wins(self):
        self.mk(".claude-proxy", "projects")
        os.environ["CLAUDE_CONFIG_DIR"] = os.path.join(self.home, ".claude")
        self.assertEqual(self.m.claude_homes(), [os.path.join(self.home, ".claude")])


if __name__ == "__main__":
    unittest.main()
