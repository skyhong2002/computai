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

    @unittest.skipIf(os.name == "nt", "POSIX collector")
    def test_retry_terminal_causes_require_matching_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            now = int(time.time()) - 5
            def stamp(t): return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
            for rel in (".t3/userdata/statev2.sqlite", ".codex/logs_2.sqlite"):
                f = root / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                db = sqlite3.connect(f)
                db.executescript(Path(helpers.fixture("upstream","clients.sql")).read_text()
                                 .replace("TIME", stamp(now)).replace("EPOCH", str(now)))
                for i, (code, detail, attempt, age, interrupt, status) in enumerate([
                    ("responseStreamDisconnected", "Selected model is at capacity.", 2, 600, True, "failed"),
                    ("serverOverloaded", "at capacity", 5, 620, False, "failed"),
                    ("responseTooManyFailedAttempts", "DO-NOT-EXPORT", 5, 711, False, "failed"),
                    ("responseStreamDisconnected", "disconnected", 5, 599, False, "failed"),
                    ("serverOverloaded", "at capacity", 2, 600, True, "completed"),
                    ("serverOverloaded", "at capacity", 2, 600, True, "cancelled"),
                    ("serverOverloaded", "at capacity", 2, 600, False, "failed"),
                    ("responseStreamDisconnected", "at capacity", 3, 940, True, "failed"),
                ], 10):
                    tid = "private-"+str(i)
                    db.execute("INSERT INTO orchestration_v2_projection_runs VALUES(?,?,?,?,?,?,?)",
                               (i,stamp(now),"codex","codex",status,stamp(now-1000),i))
                    db.execute("INSERT INTO orchestration_v2_projection_provider_threads VALUES(?,?)",
                               (i,json.dumps({"nativeThreadRef":{"nativeId":tid}})))
                    db.execute("INSERT INTO orchestration_v2_projection_turn_items VALUES(?,?,?,?)",
                               (i,"error",1,json.dumps({"failure":{"code":code, "message":detail},
                                "startedAt":stamp(now-age),"retry":{"attempt":attempt,"maxAttempts":5}})))
                    if "capacity" in detail:
                        db.execute("INSERT INTO logs VALUES(?,?,?,?,?)",
                                   (now-260,"codex_core::responses_retry","WARN","server_overloaded",tid))
                    if interrupt:
                        db.execute("INSERT INTO logs VALUES(?,?,?,?,?)",
                                   (now+1,"codex_core::tasks","INFO","interrupt received",tid))
                db.commit()
                db.close()
            raw = subprocess.check_output(["sh"],input=self.m.health_script({}),text=True,env=dict(os.environ,HOME=directory))
            self.assertNotIn("private-",raw)
            self.assertNotIn("DO-NOT-EXPORT",raw)
            tasks = {name:v for name,h,v in json.loads(raw)["tasks"]}
            c = tasks["T3/native/codex"]
            self.assertEqual((c["failed"],c["recovered"],c["overloaded"]), (6,1,5))
            self.assertEqual((c["t3_interrupted"],c["capacity_failed"],c["retry_exhausted"]), (1,2,1))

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

    def test_failures_are_not_diluted_by_a_healthy_gateway_or_other_sources(self):
        t = 1800000000
        data = {"tasks":[["T3/native/codex", t-21600, {"first":1,"recovered":3,"failed":20,"overloaded":18,"t3_interrupted":14,"capacity_failed":2,"retry_exhausted":1}],
                         ["T3/proxy/claude-proxy", t, {"first":1000}],
                         ["Hermes/bamboo", t-120, {"first":4,"failed":1}],
                         ["OpenCode", t-86400, {"failed":10}]]}
        self.m.record_health(self.db,"box",data,t)
        fleet = [{"machine":"box"}]
        report = self.m.task_report(self.db, fleet, t, "ok", False)
        self.assertEqual(report["state"],"task_fail")
        self.assertEqual(report["groups"][0]["name"],"Codex Direct")
        self.assertEqual(report["groups"][0]["total"],24)
        self.assertEqual(report["day"]["total"],1029)
        self.assertEqual(report["day"]["ok"],1008)
        for key,expected in (("t3_interrupted",14),("capacity_failed",2),("retry_exhausted",1)):
            self.assertEqual(report["day"][key],expected)
            self.assertEqual(report["recent"][key],0)
            self.assertEqual(report["groups"][0][key],expected)
            self.assertEqual(sum(h[key] for h in report["hours"]),expected)
            self.assertEqual(fleet[0]["tasks"]["T3/native/codex"][key],expected)
        self.assertEqual(report["recent"]["failed"],1)
        self.assertEqual(sum(h["failed"] for h in report["hours"]),21)
        self.assertEqual(self.m.verdict({"gateway":{"tasks":report, "state":"ok"}})["level"],"fail")

    def test_stale_empty_retry_and_recent_failure(self):
        t = 1800000000
        for counts,partial,state in [({},False,"no_tasks"),({"first":2},True,"partial"),
                                     ({"first":2},False,"task_ok"),({"recovered":1},False,"retry"),
                                     ({"failed":1},False,"task_warn"),({"failed":2},True,"task_fail")]:
            self.m.record_health(self.db,"box",{"tasks":[["CLI/codex",t,counts]]},t)
            r = self.m.task_report(self.db,[{"machine":"box"}],t,"ok",partial)
            self.assertEqual(r["state"],state)
