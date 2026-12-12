"""AI gateway（CLIProxyAPI）log：遠端 awk 計數、解析、累加進帳本、儀表板彙總。"""

import json
import os
import shutil
import subprocess
import unittest

from tests import helpers

LOG = helpers.fixture("gateway", "proxy-engine.log")
HAVE_SH = os.name != "nt" and shutil.which("sh") and shutil.which("awk")


def run_sh(script):
    out = subprocess.run(["sh"], input=script, capture_output=True, text=True, timeout=30).stdout
    return out.split("@@gateway", 1)[1]


class Script(unittest.TestCase):
    def setUp(self):
        self.m = helpers.load()

    @unittest.skipUnless(HAVE_SH, "needs sh and awk")
    def test_counts_requests_and_upstream_errors_per_hour(self):
        g = self.m.parse_gateway(run_sh(self.m.gateway_script(LOG)))
        self.assertEqual(g["size"], os.path.getsize(LOG))
        # log 的時間是那台機器的當地時間，腳本會一起回報 date +%z
        hour = lambda h: self.m.parse_gateway("file 1 1 0 %s\nr 2026-12-10T%s 0 0 0" % (g["tz"], h))["hours"].popitem()[0][0]
        h20, h21, h22 = hour("20"), hour("21"), hour("22")
        rows = g["hours"]
        # 21 點：5 個 POST（400 另計）（管理 API 和 GET 不算），成功 1，不到一秒就回 503 的 2 個是 gateway 冷卻擋下
        self.assertEqual(rows[(h21, "", "")], {"requests": 4, "ok": 1, "refused": 2, "client": 1, "probes": 1, "failed": 1})
        self.assertEqual(rows[(h20, "", "")], {"requests": 1, "ok": 1, "refused": 0, "client": 0, "probes": 0, "failed": 0})   # 被切斷的第一行略過
        self.assertEqual(rows[(h22, "", "")], {"requests": 1, "ok": 1, "refused": 0, "client": 0, "probes": 0, "failed": 0})   # 2xx 都算成功
        # 過載不管狀態碼都算過載（429 的 at capacity 也是）；其他 429 是帳號被限速
        self.assertEqual(rows[(h21, "codex", "gpt-test-sol")], {"overloaded": 2, "limited": 0, "errors": 0})
        self.assertEqual(rows[(h21, "codex", "gpt-test-luna")], {"overloaded": 0, "limited": 1, "errors": 0})
        self.assertEqual(rows[(h21, "openai-compatible-test", "test-model")], {"overloaded": 0, "limited": 0, "errors": 1})

    @unittest.skipUnless(HAVE_SH, "needs sh and awk")
    def test_reads_only_new_bytes(self):
        first = self.m.parse_gateway(run_sh(self.m.gateway_script(LOG)))
        again = self.m.parse_gateway(run_sh(self.m.gateway_script(LOG, first["ino"], first["size"])))
        self.assertEqual((again["size"], again["hours"]), (first["size"], {}))
        # 檔案變短（換檔或被截斷）就從頭讀，不會卡在舊的位置
        reset = self.m.parse_gateway(run_sh(self.m.gateway_script(LOG, first["ino"], first["size"] + 10)))
        self.assertEqual(reset["hours"], first["hours"])
        # 第一次只往回讀 first 位元組
        tail = self.m.parse_gateway(run_sh(self.m.gateway_script(LOG, first=200)))
        self.assertEqual(sum(c.get("requests", 0) for c in tail["hours"].values()), 1)

    @unittest.skipUnless(HAVE_SH, "needs sh and awk")
    def test_missing_log(self):
        self.assertIsNone(self.m.parse_gateway(run_sh(self.m.gateway_script("~/no/such/gateway.log"))))

    def test_journal_cursor(self):
        g = self.m.parse_gateway("journal +0000\ncursor s=abcd;i=3\nr 2026-12-10T21 4 3 0 2 1 1")
        self.assertIn("--after-cursor='s=abcd;i=3'", self.m.gateway_script("journal:example.service", g["ino"]))
        self.assertEqual(next(iter(g["hours"].values()))["client"], 2)
        self.assertIsNone(self.m.parse_gateway("journal +0000\nr 2026-12-10T21 1 1 0"))
        self.assertNotIn("bad;", self.m.gateway_script("journal:bad; touch x"))

    def test_path_is_quoted(self):
        s = self.m.gateway_script("~/logs/it's; rm -rf x.log")
        self.assertIn('f="$HOME"/\'logs/it\'"\'"\'s; rm -rf x.log\'', s)
        self.assertIn('[ "$ino" != "none" ]', self.m.gateway_script("/x", ino="1; reboot"))

    def test_parse_rejects_junk(self):
        self.assertIsNone(self.m.parse_gateway("r 2026-12-10T21 1 1 0"))       # 沒有 file 標頭
        g = self.m.parse_gateway("file 1 9 0 +0000\nu 2026-12-10T21 co$dex m 1 0 0\nr bad 1 1 1\n"
                                 "u 2026-12-10T21 codex gpt-x 1 x 0\nr 2026-12-10T21 3 2 -5")
        self.assertEqual(list(g["hours"].values()), [{"requests": 3, "ok": 2, "refused": 0}])


class Ledger(unittest.TestCase):
    def setUp(self):
        self.sb = helpers.Sandbox()
        os.makedirs(self.sb.config)
        with open(os.path.join(self.sb.config, "config.ini"), "w") as f:
            f.write("[machines]\ngw = gw\n\n[machine.gw]\nservices =\ngateway_log = ~/.config/ai-gateway/proxy-engine.log\n")
        self.old = dict(os.environ)
        os.environ.update(COMPUTAI_FIXTURES=helpers.fixture("machines"), COMPUTAI_CONFIG_DIR=self.sb.config)
        self.m = helpers.load()
        self.db = self.m.open_ledger(":memory:")
        self.addCleanup(self.db.close)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old)
        self.sb.close()

    def sample_at(self, t):
        os.environ["COMPUTAI_FAKE_NOW"] = str(t)
        return self.m.sample_machines(self.db)

    def test_counts_accumulate_and_offset_is_kept(self):
        self.assertEqual(self.m.machines()[0]["gateway_log"], "~/.config/ai-gateway/proxy-engine.log")
        self.sample_at(1796911000)
        self.assertEqual(self.m.gateway_state(self.db, "gw"), {"ino": "4242", "offset": 5000, "ts": 1796911000})
        self.sample_at(1796911060)
        rows = {(r["provider"], r["model"]): dict(r) for r in
                self.db.execute("SELECT * FROM gateway_hours WHERE hour = 1796907600")}
        self.assertEqual((rows[("", "")]["requests"], rows[("", "")]["ok"]), (15, 14))
        self.assertEqual((rows[("codex", "gpt-test-luna")]["overloaded"], rows[("codex", "gpt-test-luna")]["limited"]), (4, 2))
        self.assertEqual(self.m.gateway_state(self.db, "gw")["offset"], 5600)

    def test_script_carries_offset(self):
        self.db.execute("INSERT INTO meta VALUES ('gateway_offset:gw', '77 1234 5')")
        st = self.m.gateway_state(self.db, "gw")
        s = self.m.remote_script([], dict(st, path="/var/log/gw.log"))
        self.assertIn("off=1234", s)
        self.assertIn('[ "$ino" != "77" ]', s)
        self.assertNotIn("@@gateway", self.m.remote_script([]))

    def test_report(self):
        H = 1796907600   # 2026-12-10 21:00 +0800
        self.assertEqual(self.m.gateway_report(self.db, H + 600)["state"], "idle")
        g = {"ino": "1", "size": 10, "hours": {
            (H - 7200, "", ""): {"requests": 100, "ok": 70, "refused": 20},      # 兩小時前：不算在「最近」
            (H - 7200, "codex", "gpt-test-luna"): {"limited": 9},
            (H - 3600, "", ""): {"requests": 40, "ok": 36, "refused": 0},
            (H - 3600, "codex", "gpt-test-sol"): {"overloaded": 4, "errors": 1},
            (H, "", ""): {"requests": 10, "ok": 10},
            (H, "codex", "gpt-test-sol"): {"overloaded": 2},
            (H - 86400, "", ""): {"requests": 999}}}                            # 超過 24 小時
        self.m.record_gateway(self.db, "gw", g, H + 600)
        r = self.m.gateway_report(self.db, H + 600)
        self.assertEqual((r["state"], r["level"]), ("overloaded", "warn"))
        self.assertEqual((r["recent"]["requests"], r["recent"]["overloaded"], r["recent"]["success_pct"]), (50, 6, 92.0))
        self.assertEqual((r["day"]["requests"], r["day"]["limited"], r["day"]["refused"]), (150, 9, 20))
        self.assertEqual(len(r["hours"]), 24)
        self.assertEqual([x["requests"] for x in r["hours"][-3:]], [100, 40, 10])
        self.assertEqual([(x["model"], x["overloaded"], x["limited"]) for x in r["models"]],
                         [("gpt-test-luna", 0, 9), ("gpt-test-sol", 6, 0)])
        self.assertEqual(r["sources"], [{"machine": "gw", "age": 0}])
        self.m.record_gateway(self.db, "gw", {"ino": "1", "size": 20, "hours": {(H, "codex", "gpt-test-sol"): {"limited": 1}}}, H + 700)
        self.assertEqual(self.m.gateway_report(self.db, H + 700)["state"], "limited")   # 帳號被限速最優先
        self.assertIn("gateway", self.m.dashboard_state(self.db))

    def test_old_hours_are_pruned(self):
        g = {"ino": "1", "size": 10, "hours": {(0, "", ""): {"requests": 1}, (100 * 86400, "", ""): {"requests": 2}}}
        self.m.record_gateway(self.db, "gw", g, 100 * 86400 + 60)
        self.assertEqual([r[0] for r in self.db.execute("SELECT requests FROM gateway_hours")], [2])


class WebCard(unittest.TestCase):
    def test_card_shows_state_counts_and_models(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is needed for the Web DOM check")
        m = helpers.load()
        fn = m.WEB_JS.split("function gatewayCard(st)", 1)[1].split("function localRequestsCard", 1)[0]
        script = r"""
const assert = require('assert');
const t = Object.assign({}, %s, {ago: '%%s ago'});
function el(tag, attrs, ...children) {return {tag, attrs, children: children.filter((c) => c !== null && c !== undefined),
  append(...c) {this.children.push(...c);}};}
const document = {createElementNS: (ns, tag) => ({tag, attrs: {}, style: {}, children: [], textContent: '',
  setAttribute(k, v) {this.attrs[k] = v;}, append(...c) {this.children.push(...c);}})};
const fmt = (s, ...a) => a.reduce((s, x) => s.replace('%%s', x), s);
const dur = (s) => s + 's';
function hd(a, b, lv) {return el('header', {lv}, a, b);}
const ft = (...k) => el('footer', {}, ...k);
function content(e) {return typeof e === 'object' ? [e.textContent || ''].concat((e.children || []).map(content)).join(' ') : String(e);}
""" % json.dumps(m.UI["zh"]) + "function gatewayCard(st)" + fn + r"""
const hours = Array.from({length: 24}, (_, i) => ({hour: 1796824800 + i * 3600, requests: 0, ok: 0, refused: 0, overloaded: 0, limited: 0, errors: 0}));
hours[23] = {...hours[23], requests: 50, ok: 45, overloaded: 7, limited: 2};
const g = {state: 'limited', level: 'fail', busy: 5, hours,
  recent: {requests: 50, ok: 45, refused: 0, overloaded: 7, limited: 2, errors: 0, success_pct: 90},
  models: [{provider: 'codex', model: 'gpt-test-sol', overloaded: 7, limited: 2, errors: 0}],
  sources: [{machine: 'gw', age: 30}, {machine: 'gw2', age: null}]};
const withClients = gatewayCard({gateway: {...g, native:{ok:3, runs:4, overloaded:0, limited:1, transport:0, other:0, client:0, failed:0},
  fleet:[{machine:'box', age:30, seen:['T3'], missing:[], sources:{'T3/native/codex':{ok:3,limited:1}}, ingress:[2,2,0,0]}]}, lang:'zh'});
for (const label of ['T3 直連任務完成', '3/4', 'T3 直連 · codex','1 個入口']) assert(content(withClients).includes(label), label);
const day = {first:1,recovered:3,failed:20,ok:4,total:24,pct:16.7,overloaded:18,limited:0,transport:18};
const tasks = {state:"task_fail",level:"fail",day,recent:day,groups:[{...day,name:'Codex Direct',critical:true}]};
const bad = gatewayCard({gateway:{...g,tasks,state:'ok',level:'ok'},lang:'zh'});
assert.equal(bad.children[0].attrs.lv,'fail');
for(const label of ['多次失敗','一次成功','重試成功','最終失敗','16.7%','Codex Direct']) assert(content(bad).includes(label),label);
const card = gatewayCard({gateway: g, lang: 'zh'});
const text = content(card);
assert.equal(card.children[0].attrs.lv, 'fail');
for (const want of ['你的帳號被限速', '90%', 'gpt-test-sol', 'gw，30s前讀取', '等第一次讀取']) assert(text.includes(want), want);
const svg = card.children.find((c) => c.tag === 'svg');
assert.equal(svg.children.length, 2);   // 最後一小時：過載和限速兩段
assert.equal(gatewayCard({gateway: null}), null);
const quiet = gatewayCard({gateway: {...g, state: 'idle', level: '', models: [], recent: {...g.recent, success_pct: null}}, lang: 'en'});
assert(content(quiet).includes('-'));
"""
        result = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
