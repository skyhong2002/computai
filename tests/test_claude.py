import json
import os
import tempfile
import unittest
from unittest import mock

from tests import helpers

ROOT = helpers.fixture("claude")


class ClaudeParser(unittest.TestCase):
    def setUp(self):
        self.m = helpers.load()

    def test_parse_main_session(self):
        rows = {r["uid"]: r for r in self.m.parse_claude_file(
            os.path.join(ROOT, "projects", "-home-demo-alpha", "sess-1.jsonl"))}
        self.assertEqual(sorted(rows), ["msg:msg_A", "msg:msg_B", "msg:msg_C"])
        a = rows["msg:msg_A"]
        self.assertEqual(a["output"], 377)          # 半截紀錄被完整版取代
        self.assertEqual(a["reasoning"], 120)
        self.assertEqual(a["cache_write_1h"], 200)
        self.assertEqual(a["cache_read"], 1000)
        self.assertEqual(a["project"], "/home/demo/alpha")
        self.assertEqual(a["subagent"], 0)
        self.assertEqual(rows["msg:msg_B"]["model"], "claude-opus-5-5")   # 去掉 [1m]
        self.assertEqual(rows["msg:msg_B"]["cache_write_5m"], 500)
        self.assertEqual(rows["msg:msg_C"]["model"], "claude-opus-4-8@fast")

    def test_no_message_text_kept(self):
        rows = self.m.parse_claude_file(os.path.join(ROOT, "projects", "-home-demo-alpha", "sess-1.jsonl"))
        self.assertNotIn("FAKE", json.dumps(rows))

    def test_subagent_file(self):
        rows = self.m.parse_claude_file(os.path.join(
            ROOT, "projects", "-home-demo-alpha", "sess-1", "subagents", "agent-1.jsonl"))
        self.assertTrue(all(r["subagent"] == 1 for r in rows))


class ClaudeSync(unittest.TestCase):
    def setUp(self):
        self.sb = helpers.Sandbox()

    def tearDown(self):
        self.sb.close()

    def test_sync_twice_counts_once(self):
        env = {"CLAUDE_CONFIG_DIR": ROOT}
        r = self.sb.run("--sync", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("claude   +4", r.stdout)
        os.utime(os.path.join(ROOT, "projects", "-home-demo-alpha", "sess-1.jsonl"))  # 強迫重讀
        self.sb.run("--sync", **env)
        d = json.loads(self.sb.run("--summary", "--month", "2026-09", "--json", **env).stdout)
        claude = d["sources"][0]
        self.assertEqual(claude["totals"]["requests"], 4)
        self.assertEqual(claude["totals"]["output"], 377 + 50 + 20 + 40)
        # msg_A: 3*4 + 1000*0.2 + 200*8 + 377*20 = 9352 / 1e6
        opus = [x for x in claude["models"] if x["model"] == "claude-opus-5-5"][0]
        self.assertAlmostEqual(opus["cost_usd"], (9352 + 10 * 4 + 500 * 5 + 50 * 20) / 1e6)


if __name__ == "__main__":
    unittest.main()


class Incremental(unittest.TestCase):
    def test_only_new_lines_are_read(self):
        import shutil
        import tempfile
        m = helpers.load()
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        src = os.path.join(ROOT, "projects", "-home-demo-alpha", "sess-1.jsonl")
        path = os.path.join(d, "s.jsonl")
        with open(src, "rb") as f:
            lines = f.read().splitlines(True)
        with open(path, "wb") as f:
            f.write(b"".join(lines[:2]))               # 只有半截的 msg_A
        cur = {"offset": 0, "state": None}
        first = m.parse_claude_file(path, cur)
        self.assertEqual([r["output"] for r in first], [8])
        with open(path, "ab") as f:
            f.write(b"".join(lines[2:]))
        rest = {r["uid"]: r for r in m.parse_claude_file(path, cur)}
        self.assertEqual(rest["msg:msg_A"]["output"], 377)     # 完整版在後面讀到，帳本會用它覆蓋
        self.assertEqual(len(rest), 3)
        db = m.open_ledger(":memory:")
        m.add_usage(db, first)
        m.add_usage(db, rest.values())
        self.assertEqual(db.execute("SELECT SUM(output) FROM usage").fetchone()[0], 377 + 50 + 20)
        db.close()

    def test_stream_without_request_id_replaces_legacy_rows_locally_and_over_ssh(self):
        m = helpers.load()
        with tempfile.TemporaryDirectory() as root, mock.patch.object(m, "claude_roots", return_value=[root]):
            path = os.path.join(root, "session.jsonl")
            db = m.open_ledger(":memory:")
            central = m.open_ledger(":memory:")
            self.addCleanup(db.close)
            self.addCleanup(central.close)
            row = {
                "type": "assistant", "timestamp": "2026-11-27T03:00:00Z",
                "uuid": "chunk-1", "sessionId": "fixture-session",
                "message": {"id": "msg_stream", "model": "claude-fable-5-1",
                            "usage": {"cache_creation": {"ephemeral_1h_input_tokens": 358493},
                                      "output_tokens": 2}},
            }
            with open(path, "w", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
                row["uuid"] = "chunk-2"
                row["requestId"] = "request-1"
                row["message"]["usage"]["output_tokens"] = 7
                f.write(json.dumps(row) + "\n")
            legacy_rows = [
                dict(source="claude", uid=uid, ts=1795748400, output=output, cache_write_1h=358493)
                for uid, output in (("line:chunk-1", 2), ("msg_stream:request-1", 7), ("line:unavailable", 1))
            ]
            m.add_usage(db, legacy_rows)
            m.mark_file(db, path, cursor={"offset": os.path.getsize(path)})
            legacy_export = m.parse_export(m.export_usage(db)[0])
            m.merge_export(central, *legacy_export, "ssh")
            self.assertEqual(m.sync_claude(db), 1)
            with open(path, "a", encoding="utf-8") as f:
                row["uuid"] = "chunk-3"
                del row["requestId"]
                row["message"]["usage"]["output_tokens"] = 28
                chunk = json.dumps(row)
                f.write(chunk)
            self.assertEqual(m.sync_claude(db), 0)
            with open(path, "a", encoding="utf-8") as f:
                f.write("\n")
                del row["message"]["id"]
                row["uuid"] = "chunk-no-message"
                row["message"]["usage"] = {"output_tokens": 4}
                f.write(json.dumps(row) + "\n")
            self.assertEqual(m.sync_claude(db), 2)
            self.assertEqual(m.sync_claude(db), 0)
            fixed_export = m.parse_export(m.export_usage(db)[0])
            m.merge_export(central, *fixed_export, "ssh")
            m.merge_export(central, *legacy_export, "folder")
            wanted = [("line:chunk-no-message", 4), ("line:unavailable", 1), ("msg:msg_stream", 28)]
            for ledger in (db, central):
                self.assertEqual([tuple(r) for r in ledger.execute("SELECT uid, output FROM usage ORDER BY uid")],
                                 wanted)
