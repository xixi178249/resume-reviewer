"""v2.8.1 追加（清单 P1-4）：实例重启之后，评审不该逼人重新上传。

线上实测过的那一幕：`/api/extract` 拿到的会话 14 分钟就失效（免费实例重启，
内存里的会话随之清空），用户点评审看到「会话已过期，请重新上传」；
重新上传又要再花一次提取额度——一次重启白扣两次，而正文其实一直躺在浏览器里。

这套测试盯三件事：
1. 会话没了但正文带回来了 → 照样能评，报告落盘、能下载；
2. 正文也没有 → 明确回 `SESSION_EXPIRED`（可重试），并且**不扣评审额度**；
3. 页面确实会把正文带回来（首页 `text: CURRENT_RESUME`、工作台 `CHAT_EXPIRED` 重开）。
"""

from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import unittest
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
if str(ROOT / "web") not in sys.path:
    sys.path.insert(0, str(ROOT / "web"))

import server  # noqa: E402

GOOD = (
    "教育背景：2023.09-2025.06 某某大学 计算机科学与技术 硕士，GPA 3.8/4.0。\n"
    "实习经历：2024.06-2024.12 某某科技有限公司 产品实习生，负责会员体系运营，"
    "把权益规则从硬编码迁到配置中心，新增活动上线时间从 3 天缩短到 4 小时，"
    "覆盖 12 个业务方，次月留存从 31% 提升到 44%。\n"
    "项目经历：独立完成校园二手交易平台，注册用户 2400 人，日订单 60 单。\n"
    "技能：Python、SQL、Figma。\n"
)


class _ReportDir(unittest.TestCase):
    """每个测试用自己的 reports 目录，别污染仓库里的历史。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.reports = Path(self.tmp.name)
        self.patches = [
            mock.patch.object(server, "REPORTS", self.reports),
            mock.patch.object(server, "HISTORY", self.reports / ".history.json"),
            mock.patch.object(server, "MOCK", False),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()


class TextFallbackTest(_ReportDir):
    """会话没了，正文带回来就能接着评。"""

    def test_review_with_text_and_dead_session_still_works(self):
        sid = "dead-" + uuid.uuid4().hex
        r = server.api_review({
            "session_id": sid, "text": GOOD, "job": "产品运营实习", "mode": "local",
        })
        self.assertTrue(r.get("ok"), r.get("error"))
        self.assertTrue(r.get("review_id"), "评审成功必须给 review_id，否则下载与追问都断了")
        saved = [p for p in self.reports.glob("*.json") if not p.name.endswith(".meta.json")]
        self.assertTrue(saved, "报告没落盘：重启兜底只解决会话，报告该存还得存")

    def test_text_fallback_is_not_written_into_session_store(self):
        sid = "dead-" + uuid.uuid4().hex
        before = len(server.SESSIONS)
        server.api_review({"session_id": sid, "text": GOOD, "job": "产品实习", "mode": "local"})
        self.assertNotIn(sid, server.SESSIONS, "兜底的正文只用于这一次评审，不该被记成会话")
        self.assertLessEqual(len(server.SESSIONS), before + 1)

    def test_no_text_no_session_is_a_retryable_error(self):
        r = server.api_review({"session_id": "gone", "job": "产品实习", "mode": "local"})
        self.assertFalse(r.get("ok"))
        self.assertEqual(r.get("code"), "SESSION_EXPIRED")
        self.assertTrue(r.get("retryable"))
        self.assertIn("再点一次", r.get("error", ""))

    def test_fallback_text_shorter_than_threshold_is_rejected(self):
        r = server.api_review({"session_id": "gone", "text": "太短了", "mode": "local"})
        self.assertEqual(r.get("code"), "SESSION_EXPIRED")


class QuotaOrderTest(_ReportDir):
    """会话过期不扣评审额度：先确认有正文可评，再记账。"""

    @classmethod
    def setUpClass(cls):
        cls.srv_tmp = tempfile.TemporaryDirectory()
        reports = Path(cls.srv_tmp.name)
        cls.ctx = [
            mock.patch.object(server, "REPORTS", reports),
            mock.patch.object(server, "HISTORY", reports / ".history.json"),
            mock.patch.object(server, "MOCK", True),
        ]
        for p in cls.ctx:
            p.start()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.httpd.daemon_threads = True
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        for p in reversed(cls.ctx):
            p.stop()
        cls.srv_tmp.cleanup()

    def setUp(self):
        super().setUp()
        with server.RL_LOCK:
            server.RL["ips"].clear()
            server.RL["count"] = 0

    def _post(self, body):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        conn.request("POST", "/api/review", body=json.dumps(body),
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8"))
        code = resp.status
        conn.close()
        return code, data

    def test_expired_sessions_do_not_burn_the_hourly_quota(self):
        # 连点 25 次（上限是 20）：全都是「会话过期」，一次 429 都不该出现
        for i in range(25):
            code, data = self._post({"session_id": "gone", "job": "产品实习", "mode": "local"})
            self.assertEqual(code, 200, f"第 {i + 1} 次被限流挡了：{data}")
            self.assertEqual(data.get("code"), "SESSION_EXPIRED", f"第 {i + 1} 次：{data}")
        # 额度还在：带正文的一次立刻能跑
        code, data = self._post({
            "session_id": "gone", "text": GOOD, "job": "产品实习", "mode": "local",
        })
        self.assertEqual(code, 200)
        self.assertTrue(data.get("ok"), data.get("error"))


class PageCarriesTextTest(unittest.TestCase):
    """页面必须真的把正文带回来，否则服务端这条兜底永远用不上。"""

    def test_home_sends_current_resume_with_review(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("text: CURRENT_RESUME", html, "评审请求没带正文，重启后照样会被拦")
        self.assertIn("!SID && !CURRENT_RESUME", html, "只有两者都没有时才该拦人")

    def test_chat_restarts_itself_when_session_is_gone(self):
        html = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
        self.assertIn("CHAT_EXPIRED", html)
        self.assertIn("ensureChat()", html)
        self.assertIn("服务器刚重启过", html)
        self.assertIn("DOC_TEXT || ''", html)
        self.assertIn("rr_doc_text", html, "正文要存进 sessionStorage，刷新后才还有得用")
        self.assertIn("ignoreUrl", html, "旧链失效时要能跳过 URL 用正文重开")


if __name__ == "__main__":
    unittest.main(verbosity=2)
