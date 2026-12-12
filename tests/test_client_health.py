import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
import unittest

from tests import helpers


class Health(unittest.TestCase):
    def setUp(self):
        self.m = helpers.load()
        self.db = self.m.open_ledger(":memory:")
        self.addCleanup(self.db.close)

    @unittest.skipIf(os.name == "nt", "POSIX collector")
    def test_sources_are_separate_and_content_stays_local(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            for rel in (".claude/projects/x/y.jsonl", ".codex/sessions/y/m/d/t.jsonl", ".gemini/tmp/x/chats/a.jsonl"):
                f = root / rel
                f.parent.mkdir(parents=True)
                f.write_text(Path(helpers.fixture("upstream","cli.jsonl")).read_text().replace("TIME", stamp))
            for rel in (".t3/userdata/statev2.sqlite", ".hermes/state.db", ".local/share/opencode/opencode.db", ".codex/logs_2.sqlite"):
                f = root / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                db = sqlite3.connect(f)
                db.executescript(Path(helpers.fixture("upstream","clients.sql")).read_text().replace("TIME", stamp).replace("EPOCH",str(int(time.time()))))
                db.close()
            raw = subprocess.check_output(["sh"], input=self.m.health_script({}), text=True, env=dict(os.environ, HOME=directory))
            self.assertNotIn("DO-NOT-EXPORT", raw)
            d = json.loads(raw)
            self.assertFalse(d["missing"])
            counts = {name: v for name,h,v in d["rows"]}
            self.assertEqual(counts["CLI/codex"], {"ok": 1, "overloaded": 1})
            self.assertEqual(counts["CLI/claude"], {"ok": 1, "limited": 1})
            self.assertEqual(counts["CLI/gemini"], {"ok": 1})
            self.assertEqual(counts["Retry/codex"], {"overloaded": 1})
            self.assertEqual(counts["Hermes/.hermes"], {"ok": 1})
            self.assertEqual(counts["OpenCode"], {"failed": 1})
            self.assertEqual(counts["T3/native/antigravity"], {"transport": 1})
            tasks = {name: v for name,h,v in d["tasks"]}
            self.assertNotIn("private-thread", raw)
            self.assertNotIn("CLI/codex", tasks)
            self.assertEqual(tasks["T3/native/antigravity"], {"failed":1,"limited":1,"transport":1})
            self.assertEqual(tasks["T3/proxy/codex-proxy"], {"recovered":1,"overloaded":1})
            self.assertEqual(tasks["Hermes/.hermes"], {"first":1,"failed":1})
            self.assertEqual(tasks["T3/native/claudeAgent"], {"first":1})
            self.assertEqual(tasks["CLI/gemini"], {"first":1})
            self.assertEqual(counts["T3/proxy/codex-proxy"], {"ok": 1})
            now = int(time.time())
            for _ in range(2):
                self.m.record_health(self.db, "node", d, now)
            fleet,native = self.m.client_report(self.db, [{"name":"node","upstream":True}], now, now-3600, now)
            self.assertEqual((native["runs"],native["ok"],native["transport"]), (2,1,1))

    def test_ingress_baseline_restart_and_staleness(self):
        for t,n in [(3600,200),(3690,210),(3780,3)]:
            self.m.record_health(self.db, "node", dict(ingress=[n,n,0,0],rows=[]), t)
        fleet, native = self.m.client_report(self.db, [{"name":"node","upstream":True}], 4800, 0, 4800)
        self.assertTrue(fleet[0]["stale"])
        self.assertEqual(fleet[0]["ingress"], [13,13,0,0])
        self.assertEqual(native["runs"],0)

    @unittest.skipIf(os.name == "nt", "POSIX collector")
    def test_kept_tail_after_trimming_is_not_replayed(self):
        with tempfile.TemporaryDirectory() as directory:
            f = Path(directory)/"log"
            rows = Path(helpers.fixture("gateway","proxy-engine.log")).read_text().splitlines(True)
            f.write_text("".join(rows[:-1]))
            def read(**kw):
                raw = subprocess.check_output(["sh"],input=self.m.gateway_script(str(f), **kw), text=True)
                return self.m.parse_gateway(self.m.sections(raw)["gateway"])
            first = read()
            f.write_text("".join(rows[-6:]))
            second = read(ino=first["ino"],offset=first["size"],mark=first["mark"])
            self.assertEqual(sum(r.get("requests",0) for r in second["hours"].values()),1)
            self.assertEqual(len(second["hours"]),1)
