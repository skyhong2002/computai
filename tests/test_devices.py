import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from tests import helpers


class Migration(unittest.TestCase):
    def test_old_ledger_gets_a_device_column(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, tmp)
        path = os.path.join(tmp, "old.sqlite")
        old = sqlite3.connect(path)
        old.execute("CREATE TABLE usage (source TEXT NOT NULL, uid TEXT NOT NULL, ts INTEGER NOT NULL, "
                    "model TEXT NOT NULL DEFAULT '', project TEXT NOT NULL DEFAULT '', session TEXT NOT NULL DEFAULT '', "
                    "input INTEGER NOT NULL DEFAULT 0, cache_read INTEGER NOT NULL DEFAULT 0, "
                    "cache_write_5m INTEGER NOT NULL DEFAULT 0, cache_write_1h INTEGER NOT NULL DEFAULT 0, "
                    "output INTEGER NOT NULL DEFAULT 0, reasoning INTEGER NOT NULL DEFAULT 0, "
                    "requests INTEGER NOT NULL DEFAULT 1, subagent INTEGER NOT NULL DEFAULT 0, cost_usd REAL, "
                    "PRIMARY KEY (source, uid))")
        old.execute("INSERT INTO usage (source, uid, ts, output) VALUES ('claude', 'a', 1, 5)")
        old.commit()
        old.close()
        m = helpers.load()
        db = m.open_ledger(path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT device FROM usage").fetchone()[0], "")   # 舊資料都是這台的
        m.add_usage(db, [{"source": "codex", "uid": "b", "ts": 2, "device": "dev-2"}])
        self.assertEqual(db.execute("SELECT device FROM usage WHERE uid = 'b'").fetchone()[0], "dev-2")

    def test_gemini_uid_upgrade_keeps_old_usage_and_file_cursor(self):
        sb = helpers.Sandbox()
        self.addCleanup(sb.close)
        m = helpers.load()
        path = os.path.join(sb.root, "old.sqlite")
        raw = "private-session:private-message"
        uid = m.gemini_usage_uid(raw)
        cursor = {"offset": 123, "state": {"session": "private-session", "kind": "main"}}
        old = m.open_ledger(path)
        with old:
            old.execute("DELETE FROM meta WHERE key = 'gemini_uid_v1'")
            old.executemany("INSERT INTO usage (source, uid, ts, session, output) VALUES ('gemini', ?, 1, ?, ?)",
                            ((raw, "private-session", 10), (uid, "private-session", 5),
                             ("private-session:other-message", "private-session", 20)))
            m.mark_file(old, "session.jsonl", (123, 456), cursor)
        old.close()

        for _ in range(2):
            db = m.open_ledger(path)
            try:
                self.assertEqual(m.file_cursor(db, "session.jsonl"), cursor)
                self.assertEqual({tuple(r) for r in db.execute("SELECT uid, output, session FROM usage")},
                                 {(uid, 10, "private-session"),
                                  (m.gemini_usage_uid("private-session:other-message"), 20, "private-session")})
                self.assertEqual(m.add_usage(db, [dict(source="gemini", uid=raw, ts=1, output=10)]), 0)
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()


class SharedFolder(unittest.TestCase):
    """兩台電腦經由共用資料夾合併：A 有 log，B 沒有；B 同步後看得到 A 的用量，而且帳本裡沒有任何內容文字。"""

    def setUp(self):
        self.a, self.b = helpers.Sandbox(), helpers.Sandbox()
        self.share = os.path.join(self.a.root, "share")
        for sb, name in ((self.a, "alpha-mac"), (self.b, "beta-pc")):
            os.makedirs(sb.config)
            with open(os.path.join(sb.config, "config.ini"), "w") as f:
                f.write("[devices]\nfolder = %s\nname = %s\n" % (self.share, name))

    def tearDown(self):
        self.a.close()
        self.b.close()

    def run_a(self, *args):
        return self.a.run(*args, CLAUDE_CONFIG_DIR=helpers.fixture("claude"), CODEX_HOME=helpers.fixture("codex"))

    def ledger(self, sb):
        db = sqlite3.connect(os.path.join(sb.data, "ledger.sqlite"))
        self.addCleanup(db.close)
        return db

    def test_merge_dedupe_privacy_and_bad_files(self):
        r = self.run_a("--sync")
        self.assertEqual(r.returncode, 0, r.stderr)
        files = sorted(os.listdir(self.share))
        self.assertEqual(len(files), 2, files)                        # <代號>.jsonl 和 <代號>.json
        a_rows = self.ledger(self.a).execute("SELECT COUNT(*) FROM usage WHERE source IN ('claude', 'codex')").fetchone()[0]
        self.assertGreater(a_rows, 0)
        r = self.b.run("--sync")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.b.run("--sync")                                          # 再同步一次不會重複計算
        db = self.ledger(self.b)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM usage WHERE device != ''").fetchone()[0], a_rows)
        self.assertEqual(db.execute("SELECT name, error FROM devices").fetchall(), [("alpha-mac", "")])
        projects = {r[0] for r in db.execute("SELECT DISTINCT project FROM usage")}
        self.assertIn("alpha", projects)                              # 只留資料夾名稱
        self.assertFalse(any("/" in p for p in projects), projects)
        # 隱私：fixture 裡的假 prompt、回應、路徑、session id 都不會出現在共用資料夾或 B 的帳本
        dump = "\n".join(db.iterdump())
        for name in files:
            with open(os.path.join(self.share, name), encoding="utf-8") as f:
                dump += f.read()
        for secret in ("FAKE PROMPT", "FAKE ASSISTANT", "/home/demo", "sess-1"):
            self.assertNotIn(secret, dump)
        # 總覽照機器分組；超過 10 分鐘沒回報就標成 stale
        r = self.b.run("--summary", "--month", "2026-09", "--no-sync")
        self.assertIn("alpha-mac", r.stdout)
        self.assertIn("beta-pc", r.stdout)
        self.assertNotIn("(stale)", r.stdout)
        late = str(int(__import__("time").time()) + 3600)
        self.assertIn("(stale)", self.b.run("--summary", "--no-sync", COMPUTAI_FAKE_NOW=late).stdout)
        r = self.b.run("--summary", "--month", "2026-09", "--by", "device", "--no-sync")
        self.assertIn("alpha-mac", r.stdout)
        r = self.b.run("--doctor", "--no-sync")
        self.assertIn("alpha-mac reported", r.stdout)
        self.assertNotIn("alpha-mac", self.b.run("--doctor", "--no-sync", "--redact").stdout)
        # A 的檔案壞掉：B 保留上一份好的結果，記下原因
        data = [n for n in files if n.endswith(".jsonl")][0]
        with open(os.path.join(self.share, data), "a", encoding="utf-8") as f:
            f.write("{broken\n")
        self.b.run("--sync")
        self.assertEqual(db.execute("SELECT COUNT(*) FROM usage WHERE device != ''").fetchone()[0], a_rows)
        self.assertIn("not JSON", db.execute("SELECT error FROM devices").fetchone()[0])

    def test_upgrade_rereads_an_unchanged_export_for_gemini(self):
        result = self.a.run("--sync", GEMINI_CLI_HOME=helpers.fixture("gemini"),
                            CLAUDE_CONFIG_DIR=helpers.fixture("claude"))
        self.assertEqual(result.returncode, 0, result.stderr)
        m = helpers.load()
        export = next(name for name in os.listdir(self.share) if name.endswith(".jsonl"))
        path = os.path.join(self.share, export)
        with open(path, encoding="utf-8") as f:
            header, *legacy_rows = f.read().splitlines()
        legacy_header = json.loads(header)
        self.assertEqual(len(legacy_header.pop("gemini_rows")), 3)
        head, rows = m.parse_export("\n".join([json.dumps(legacy_header)] + legacy_rows))
        os.makedirs(self.b.data)
        db = m.open_ledger(os.path.join(self.b.data, "ledger.sqlite"))
        self.addCleanup(db.close)
        with db, mock.patch.dict(os.environ, self.b.env()):
            self.assertGreater(m.merge_export(db, head, rows, "folder"), 0)
            m.mark_file(db, path)  # 舊接收端只記檔案簽章，沒有 Gemini 解析狀態
            self.assertIsNone(m.file_changed(db, path))
            self.assertEqual(m.read_device_folder(db, self.share), 3)
            self.assertEqual(m.read_device_folder(db, self.share), 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM usage").fetchone()[0], len(rows) + 3)


class ExportCommand(unittest.TestCase):
    def test_export_usage_round_trip(self):
        sb = helpers.Sandbox()
        self.addCleanup(sb.close)
        env = dict(CLAUDE_CONFIG_DIR=helpers.fixture("claude"), CODEX_HOME=helpers.fixture("codex"))
        r = sb.run("--export-usage", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        m = helpers.load()
        head, rows = m.parse_export(r.stdout)
        self.assertTrue(rows)
        self.assertNotIn("FAKE", r.stdout)
        late = max(x["ts"] for x in rows)
        r = sb.run("--export-usage", str(late), **env)
        self.assertEqual([x["ts"] for x in m.parse_export(r.stdout)[1]], [x["ts"] for x in rows if x["ts"] >= late])
        for bad in ('{"computai_export": 1, "device": "x"}', '{"computai_export": 2}',
                    r.stdout.replace('"claude"', '"local"', 1).replace('"cols"', '"cols"')):
            with self.assertRaises(ValueError):
                m.parse_export(bad)

    def test_export_usage_includes_only_anonymized_gemini_usage(self):
        sb = helpers.Sandbox()
        self.addCleanup(sb.close)
        result = sb.run("--export-usage", GEMINI_CLI_HOME=helpers.fixture("gemini"))
        self.assertEqual(result.returncode, 0, result.stderr)
        m = helpers.load()
        _head, rows = m.parse_export(result.stdout)
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["source"] == "gemini" and m.GEMINI_UID.fullmatch(r["uid"]) for r in rows))
        for private in ("FAKE", "/home/demo", "aaaa1111-0000-4000-8000-000000000001", '"g1"', '"g2"', '"s1"'):
            self.assertNotIn(private, result.stdout)

    def test_mixed_export_keeps_v1_rows_and_validates_gemini_extension(self):
        m = helpers.load()
        sender = m.open_ledger(":memory:")
        self.addCleanup(sender.close)
        m.add_usage(sender, [dict(source=source, uid="session:" + source, ts=i)
                             for i, source in enumerate(("claude", "gemini", "codex"), 1)])
        text, count = m.export_usage(sender)
        header, *legacy_rows = map(json.loads, text.splitlines())
        self.assertEqual((header["computai_export"], count), (1, 3))
        self.assertEqual([r[0] for r in legacy_rows], ["claude", "codex"])
        head, rows = m.parse_export(text)
        self.assertTrue(head["gemini"])
        self.assertEqual([r["source"] for r in rows], ["claude", "gemini", "codex"])

        gemini = header.pop("gemini_rows")[0]
        legacy_text = "\n".join(map(json.dumps, [header] + legacy_rows))
        head, rows = m.parse_export(legacy_text)
        self.assertFalse(head["gemini"])
        self.assertEqual([r["source"] for r in rows], ["claude", "codex"])
        # 早期把 Gemini 放在 JSONL 主體的匯出仍可讀，並使用相同 uid。
        raw_gemini = list(gemini)
        raw_gemini[1] = "session:gemini"
        _, rows = m.parse_export(legacy_text + "\n" + json.dumps(raw_gemini))
        self.assertEqual(rows[-1]["uid"], gemini[1])

        for malformed in (None, [legacy_rows[0]], [raw_gemini], [gemini[:-1]]):
            with self.subTest(extension=malformed), self.assertRaises(ValueError):
                bad_header = dict(header, gemini_rows=malformed)
                m.parse_export("\n".join(map(json.dumps, [bad_header] + legacy_rows)))

    def test_gemini_dedupes_local_folder_and_ssh_usage(self):
        m = helpers.load()
        sender, receiver = m.open_ledger(":memory:"), m.open_ledger(":memory:")
        self.addCleanup(sender.close)
        self.addCleanup(receiver.close)
        row = dict(source="gemini", uid="private-session:message", session="private-session", ts=1, output=5)
        m.add_usage(receiver, [row])
        m.add_usage(sender, [dict(row, output=10, project=r"C:\private-parent\demo")])
        text, count = m.export_usage(sender)
        self.assertEqual(count, 1)
        self.assertNotIn("private-", text)
        head, rows = m.parse_export(text)
        self.assertEqual(rows[0]["project"], "demo")
        self.assertEqual(m.merge_export(receiver, head, rows, "folder"), 1)
        self.assertEqual(m.merge_export(receiver, head, rows, "ssh"), 0)
        self.assertEqual([tuple(r) for r in receiver.execute("SELECT uid, output, session, device FROM usage")],
                         [(m.gemini_usage_uid(row["uid"]), 10, "private-session", "")])


@unittest.skipIf(os.name == "nt", "runs the remote side through sh")
class SshPull(unittest.TestCase):
    """B：用 SSH 拉。這裡的「遠端」是本機的 sh，但走的是同一套指令：檢查 python3、送檔案、匯出、合併。"""

    def setUp(self):
        self.sb = helpers.Sandbox()
        self.old = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.sb.env(CLAUDE_CONFIG_DIR=helpers.fixture("claude"), CODEX_HOME=helpers.fixture("codex")))
        self.m = helpers.load()
        self.db = self.m.open_ledger()

    def tearDown(self):
        self.db.close()
        os.environ.clear()
        os.environ.update(self.old)
        self.sb.close()

    def test_pull_copies_once_and_merges(self):
        box = {"name": "box", "host": "local", "usage": "pull"}
        calls = []
        real = self.m.run_script
        self.m.run_script = lambda host, script, timeout=25: calls.append(script[:20]) or real(host, script, timeout)
        added, err = self.m.pull_device(self.db, box)
        self.assertEqual(err, "")
        self.assertGreater(added, 0)
        remote = os.path.join(self.sb.root, ".cache", "computai")
        self.assertTrue(os.path.exists(os.path.join(remote, "computai")))
        self.assertEqual([tuple(r) for r in self.db.execute("SELECT name, via FROM devices")], [("box", "ssh")])
        n = len(calls)
        self.assertEqual(self.m.pull_device(self.db, box), (0, ""))       # 已經有了：不重送、不重複計算
        self.assertEqual(len(calls) - n, 2)                                 # 只有檢查和匯出
        self.assertNotIn("FAKE", "\n".join(self.db.iterdump()))

    def test_upgrade_backfills_only_gemini_until_success_then_uses_both_cursors(self):
        t = 1791000000
        cutoff = t - 86400
        old_claude = dict(source="claude", uid="old-claude", ts=t - 3 * 86400, output=10)
        old_gemini = dict(source="gemini", uid="old-session:old-message", ts=t - 3 * 86400, output=15)
        recent_gemini = dict(source="gemini", uid="recent-session:recent-message", ts=t - 3600, output=20)
        remote_db = self.m.open_ledger(os.path.join(self.sb.root, ".cache", "computai", "data", "ledger.sqlite"))
        self.addCleanup(remote_db.close)
        remote_id, _ = self.m.local_device(remote_db)
        with remote_db:
            self.m.add_usage(remote_db, [old_claude, old_gemini, recent_gemini,
                                         dict(source="claude", uid="new-claude", ts=cutoff + 1, output=30),
                                         dict(source="codex", uid="new-codex", ts=cutoff + 2, output=40)])
        self.m.add_usage(self.db, [dict(old_claude, device=remote_id)])
        self.db.executemany("INSERT INTO meta VALUES (?, ?)",
                            (("pull_since:box", str(cutoff)), ("pull_sessions:box", self.m.EXPORT_SESSION_VERSION)))
        box = {"name": "box", "host": "local", "usage": "pull"}
        real = self.m.run_script
        attempts, sent = [], []

        def run(host, script, timeout=25):
            if "--export-usage" not in script:
                return real(host, script, timeout)
            attempts.append(script)
            if len(attempts) == 1:
                return "{broken"
            text = real(host, script, timeout)
            sent.append({r["uid"] for r in self.m.parse_export(text)[1]})
            return text

        def cursor(key):
            return self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()

        with mock.patch.object(self.m, "run_script", side_effect=run), mock.patch.dict(
                os.environ, self.sb.env(COMPUTAI_FAKE_NOW=t)):
            self.assertIn("bad export", self.m.pull_device(self.db, box)[1])
            self.assertIsNone(cursor("pull_gemini_since:box"))
            self.assertEqual(cursor("pull_since:box")[0], str(cutoff))
            self.assertEqual(self.m.pull_device(self.db, box), (4, ""))
            self.assertEqual(cursor("pull_gemini_since:box")[0], str(cutoff))
            with remote_db:
                self.m.add_usage(remote_db, [dict(recent_gemini, output=25)])
            self.assertEqual(self.m.pull_device(self.db, box), (1, ""))
            self.assertEqual(self.m.pull_device(self.db, box), (0, ""))
        old_uid = self.m.gemini_usage_uid(old_gemini["uid"])
        recent_uid = self.m.gemini_usage_uid(recent_gemini["uid"])
        self.assertEqual(sent, [{"new-claude", "new-codex", old_uid, recent_uid},
                                {"new-claude", "new-codex", recent_uid},
                                {"new-claude", "new-codex", recent_uid}])
        self.assertEqual(attempts[:2], [self.m.pull_export_script(cutoff, 0)] * 2)
        self.assertEqual(attempts[2:], [self.m.pull_export_script(cutoff, cutoff)] * 2)
        self.assertEqual(self.db.execute("SELECT COUNT(*), SUM(output) FROM usage").fetchone()[:], (5, 120))

    def test_no_python_on_the_other_side(self):
        self.m.run_script = lambda host, script, timeout=25: "NOPY\n"
        self.assertEqual(self.m.pull_device(self.db, {"name": "box", "host": "box"}), (0, "python3 not found there"))


class Card(unittest.TestCase):
    def test_card_counts_devices_without_naming_them(self):
        m = helpers.load()
        db = m.open_ledger(":memory:")
        self.addCleanup(db.close)
        t = 1790000000
        m.add_usage(db, [{"source": "claude", "uid": "a", "ts": t - 3600, "model": "claude-opus-5-5", "output": 100},
                         {"source": "claude", "uid": "b", "ts": t - 3600, "model": "claude-opus-5-5", "output": 100,
                          "device": "dev-secret-box"}])
        m.note_device(db, "dev-secret-box", name="secret-box", seen=t)
        c = m.card_data(db, "30d", prices={}, plan_table={}, t=t)
        self.assertEqual(c["devices"], 2)
        svg = m.render_card_svg(c, t=t)
        self.assertIn("2 RIGS", svg)
        self.assertNotIn("secret", svg)


class Throttle(unittest.TestCase):
    def test_background_sync_does_not_rewrite_every_30_seconds(self):
        sb = helpers.Sandbox()
        self.addCleanup(sb.close)
        old = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(old)))
        os.environ.update(sb.env())
        m = helpers.load()
        db = m.open_ledger()
        self.addCleanup(db.close)
        folder = os.path.join(sb.root, "share")
        t = 1790000000
        m.add_usage(db, [{"source": "claude", "uid": "1", "ts": t - 60, "output": 5}])
        self.assertEqual(m.write_device_files(db, folder, t=t), 1)
        m.add_usage(db, [{"source": "claude", "uid": "2", "ts": t - 30, "output": 5}])
        self.assertIsNone(m.write_device_files(db, folder, t=t + 30))      # 有變，但 2 分鐘內不重寫
        self.assertEqual(m.write_device_files(db, folder, t=t + 130), 2)
        self.assertIsNone(m.write_device_files(db, folder, t=t + 200))     # 沒變就不寫
