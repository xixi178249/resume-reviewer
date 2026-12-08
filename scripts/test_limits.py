"""v2.8：正文长度上限 + 新增「AI 产品」行业（清单 v2.7.7 第 5、6 条）。

两个毛病都出在「配置一件事、代码里又算一遍」：
1. 页数上限在 schema 里是 5（`estimated_pages.maximum`），但服务端事先不知道，
   5500 字要跑完整轮评审才报「6 页超出 5 页」——用户白等一轮，还可能真的花了钱。
2. 行业只有 11 个，投「AI 产品实习」时最接近的只有「产品/运营」，权重表里没有
   大模型落地经验的强调位；而清单实测的岗位正好是 AI 产品。

所以这一套测试盯两件事：上限只有一个真源、加行业时四个地方（配置 / prompt 表 /
schema enum / 规则页）必须一起动。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
if str(ROOT / "web") not in sys.path:
    sys.path.insert(0, str(ROOT / "web"))

import rubric  # noqa: E402
import server  # noqa: E402


def _filler(n: int) -> str:
    """造一份 n 字的「像简历」的正文。

    不能用同一个字重复（会被当成键盘乱敲），也不能太贫乏（会走建议模式）；
    这里按真实简历的骨架反复堆，保证既长又不像垃圾。
    """
    block = (
        "教育背景：2023.09-2025.06 某某大学 计算机科学与技术 硕士，GPA 3.8/4.0。\n"
        "实习经历：2024.06-2024.12 某某科技有限公司 产品实习生，"
        "负责需求调研与原型设计，落地 3 个功能，周活提升 18%，"
        "并输出 12 份竞品分析报告。\n"
        "项目经历：独立完成校园二手交易平台，注册用户 2400 人，"
        "日订单 60 单，使用 Python 与 MySQL 实现，代码托管在 GitHub。\n"
        "技能：Python、SQL、Figma、Axure，通过 CET-6（560 分）。\n"
    )
    out = []
    total = 0
    while total < n:
        out.append(block)
        total += len(block)
    return "".join(out)[:n]


class LimitsConfigTest(unittest.TestCase):
    """上限只认配置一处，字符上限由页数算出来。"""

    def test_limits_shape(self):
        lim = rubric.limits()
        self.assertEqual(lim["max_pages"], 5, "schema 里 estimated_pages 的上限是 5，配置必须一致")
        self.assertEqual(
            lim["max_chars"],
            int(rubric.num("format.pages_chars")) * lim["max_pages"],
            "字符上限必须由 pages_chars × max_pages 算出来，不许另写一个数",
        )

    def test_schema_page_maximum_matches_config(self):
        schema = json.loads((ROOT / "prompts" / "output-schema-v1.8.json").read_text(encoding="utf-8"))
        node = schema["properties"]["format_review"]["properties"]["text_level"]["properties"]["estimated_pages"]
        self.assertEqual(
            node["maximum"], rubric.limits()["max_pages"],
            "schema 的 estimated_pages.maximum 与 limits.max_pages 必须同一个数，"
            "否则「前置上限」和「事后门禁」会互相打架",
        )

    def test_max_chars_covers_a_real_two_page_resume(self):
        # 一页 900 字：两页 1800 字必须放行，否则正常简历会被上限误杀
        self.assertGreaterEqual(rubric.limits()["max_chars"], 1800)


class TooLongServerTest(unittest.TestCase):
    """超长正文在评审之前就被拦住，不进引擎、不写报告。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old = (server.REPORTS, server.HISTORY, server.MOCK)
        server.REPORTS = Path(self.tmp.name)
        server.HISTORY = server.REPORTS / ".history.json"
        server.MOCK = False
        self.sid = "sess-" + uuid.uuid4().hex
        self.lim = rubric.limits()

    def tearDown(self):
        server.REPORTS, server.HISTORY, server.MOCK = self._old
        server.SESSIONS.pop(self.sid, None)
        self.tmp.cleanup()

    def _put(self, text):
        server.SESSIONS[self.sid] = {
            "name": "长简历.txt", "text": text, "images": [],
            "images_allowed": False, "notes": [], "content_sha256": "",
        }

    def review(self, **payload):
        payload.setdefault("session_id", self.sid)
        payload.setdefault("job", "产品经理实习")
        return server.api_review(payload)

    def test_over_limit_is_rejected_before_review(self):
        self._put(_filler(self.lim["max_chars"] + 1000))
        r = self.review(mode="local")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "RESUME_TOO_LONG")
        self.assertEqual(r["max_chars"], self.lim["max_chars"])
        self.assertEqual(r["max_pages"], self.lim["max_pages"])
        # 文案要能照做：给字数、给页数、给上限、给下一步
        self.assertIn(str(self.lim["max_chars"]), r["error"])
        self.assertIn("页", r["error"])
        self.assertIn("删", r["error"])

    def test_over_limit_message_pages_are_rounded_up(self):
        # 正好超一个字也要算成「下一页」，不能显示成「5 页」（用户会以为没超）
        self._put(_filler(self.lim["max_chars"] + 1))
        r = self.review(mode="local")
        self.assertEqual(r["code"], "RESUME_TOO_LONG")
        self.assertIn(str(self.lim["max_pages"] + 1), r["error"])

    def test_exactly_at_limit_is_not_rejected_by_length(self):
        self._put(_filler(self.lim["max_chars"]))
        r = self.review(mode="local")
        self.assertNotEqual(r.get("code"), "RESUME_TOO_LONG", "上限本身是允许的，不能把边界当成超")
        self.assertTrue(r.get("ok"), r.get("error"))

    def test_over_limit_does_not_write_report(self):
        self._put(_filler(self.lim["max_chars"] + 2000))
        self.review(mode="local")
        left = [p.name for p in Path(self.tmp.name).glob("*.json")]
        self.assertEqual(left, [], "被长度拦下的正文不该留下报告/历史，否则会污染分差")


class AiProductIndustryTest(unittest.TestCase):
    """新增行业要四处同步：配置、prompt 权重表、schema enum、规则页。"""

    KEY = "ai_product"

    def test_industry_exists_and_sums_to_100(self):
        keys = {k for k, _l, _e in rubric.list_industries()}
        self.assertIn(self.KEY, keys, "清单第 6 条：行业下拉缺「AI 产品」")
        weights = rubric.weights_for(self.KEY)
        self.assertAlmostEqual(sum(weights.values()), 1.0, places=6)
        # 与「产品/运营」相比，把 role_fit 再抬高一点：AI 岗更看「真做过」
        self.assertGreater(
            weights["role_fit"], rubric.weights_for("product")["role_fit"],
            "AI 产品岗应比通用产品岗更强调岗位对口（大模型落地经验）",
        )

    def test_industry_has_label_and_emphasis(self):
        profile = rubric.industry_profile(self.KEY)
        self.assertTrue(profile["label"])
        self.assertIn("AI", profile["label"])
        self.assertTrue(profile["emphasis"].strip(), "每个行业都要有一句「这一行看什么」")

    def test_prompt_table_has_the_row(self):
        prompt = (ROOT / "prompts" / "system-v1.8.md").read_text(encoding="utf-8")
        weights = rubric.weights_for(self.KEY)
        row = "/".join(str(round(weights[k] * 100)) for k in
                       ("role_fit", "impact", "evidence_quality", "structure", "competitiveness"))
        self.assertIn(f"`{self.KEY}`", prompt, "prompt 的行业权重表必须列出新行业")
        self.assertIn(row, prompt, f"prompt 里该行业的权重必须是 {row}，与配置一致")

    def test_schema_enum_has_it(self):
        schema = json.loads((ROOT / "prompts" / "output-schema-v1.8.json").read_text(encoding="utf-8"))
        enum = schema["properties"]["industry"]["enum"]
        self.assertIn(self.KEY, enum, "schema 的 industry 枚举必须加上，否则模型回这个值会被判违约")
        self.assertEqual(set(enum), {k for k, _l, _e in rubric.list_industries()},
                         "schema 枚举与配置键集必须完全一致（多一个少一个都是漂移）")

    def test_rules_doc_lists_it(self):
        doc = (ROOT / "docs" / "评分规则.md").read_text(encoding="utf-8")
        self.assertIn(self.KEY, doc, "公开的评分规则页要能查到新行业的权重")


class RouteTest(unittest.TestCase):
    """真起一个服务：页面走人看的 404，接口走 JSON（清单第 3 条）。"""

    @classmethod
    def setUpClass(cls):
        import threading
        from http.server import ThreadingHTTPServer
        from unittest import mock

        cls.tmp = tempfile.TemporaryDirectory()
        reports = Path(cls.tmp.name)
        cls.patches = [
            mock.patch.object(server, "REPORTS", reports),
            mock.patch.object(server, "HISTORY", reports / ".history.json"),
            mock.patch.object(server, "MOCK", True),
        ]
        for p in cls.patches:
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
        for p in reversed(cls.patches):
            p.stop()
        cls.tmp.cleanup()

    def _get(self, path):
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        conn.request("GET", path)
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", "replace")
        ctype = resp.getheader("Content-Type") or ""
        code = resp.status
        conn.close()
        return code, ctype, body

    def test_wrong_page_returns_html_404(self):
        code, ctype, body = self._get("/zhenduan")
        self.assertEqual(code, 404)
        self.assertIn("text/html", ctype, "附错页面地址的人不该看到一行 JSON")
        self.assertIn("404", body)
        self.assertIn("回首页", body)
        self.assertIn('href="/"', body)
        self.assertFalse(body.lstrip().startswith("{"), "页面 404 不能是 JSON")

    def test_wrong_page_escapes_the_path(self):
        code, _ctype, body = self._get("/a?x=<b>")
        self.assertEqual(code, 404)
        self.assertNotIn("<b>", body, "请求路径必须转义后再上屏")
        self.assertIn("&lt;b&gt;", body)

    def test_wrong_api_returns_json_404(self):
        code, ctype, body = self._get("/api/nope")
        self.assertEqual(code, 404)
        self.assertIn("application/json", ctype, "接口调用方要能解析，不能给它 HTML")
        self.assertIn('"ok": false', body.replace("False", "false"))

    def test_health_exposes_limits_and_industries(self):
        import json as _json

        code, _ctype, body = self._get("/api/health")
        self.assertEqual(code, 200)
        data = _json.loads(body)
        self.assertEqual(data["limits"]["max_chars"], rubric.limits()["max_chars"])
        keys = [i["key"] for i in data["industries"]]
        self.assertIn("ai_product", keys, "下拉选项由 /api/health 提供，新行业必须出现在这里")
        self.assertEqual(keys[0], "default", "default 永远排第一（不选行业时的兜底）")


if __name__ == "__main__":
    unittest.main(verbosity=2)
