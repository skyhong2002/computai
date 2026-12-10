"""AI gateway（CLIProxyAPI）log：遠端 awk 計數、解析、累加進帳本、儀表板彙總。"""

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
        hour = lambda h: self.m.parse_gateway("file 1 1 0 +0800\nr 2026-12-10T%s 0 0 0" % h)["hours"].popitem()[0][0]
        h20, h21, h22 = hour("20"), hour("21"), hour("22")
        rows = g["hours"]
        # 21 點：5 個 POST（管理 API 和 GET 不算），成功 1，不到一秒就回 503 的 2 個是 gateway 冷卻擋下
        self.assertEqual(rows[(h21, "", "")], {"requests": 5, "ok": 1, "refused": 2})
        self.assertEqual(rows[(h20, "", "")], {"requests": 1, "ok": 1, "refused": 0})   # 被切斷的第一行略過
        self.assertEqual(rows[(h22, "", "")], {"requests": 1, "ok": 1, "refused": 0})   # 2xx 都算成功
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

    def test_path_is_quoted(self):
        s = self.m.gateway_script("~/logs/it's; rm -rf x.log")
        self.assertIn('f="$HOME"/\'logs/it\'"\'"\'s; rm -rf x.log\'', s)
        self.assertIn('[ "$ino" != "none" ]', self.m.gateway_script("/x", ino="1; reboot"))

    def test_parse_rejects_junk(self):
        self.assertIsNone(self.m.parse_gateway("r 2026-12-10T21 1 1 0"))       # 沒有 file 標頭
        g = self.m.parse_gateway("file 1 9 0 +0000\nu 2026-12-10T21 co$dex m 1 0 0\nr bad 1 1 1\n"
                                 "u 2026-12-10T21 codex gpt-x 1 x 0\nr 2026-12-10T21 3 2 -5")
        self.assertEqual(list(g["hours"].values()), [{"requests": 3, "ok": 2, "refused": 0}])


if __name__ == "__main__":
    unittest.main()
