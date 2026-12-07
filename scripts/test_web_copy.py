"""页面文案与门槛的「不许自相矛盾」测试。

为什么单独一个套件：用户读到的每一个数字，都可能来自三个地方——
`config/rubric.yaml`（真值）、`web/index.html`（页面写的）、`docs/评分规则.md`（公开文档）。
外部评测报告就是被这几处不一致绊住的（页面说 80 字、规则页写 40；
首屏承诺 15~45 秒，实际默认走的是 1~5 秒的基础评测）。
这个套件把「三处必须一致」变成断言，改错就红。
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

import rubric  # noqa: E402

INDEX = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
CHAT = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")


class CopyConsistencyTest(unittest.TestCase):
    """已经被评测报告点过名的错话，不许再出现。"""

    def test_no_stale_threshold_in_page(self):
        self.assertNotIn("至少要 80 个字", INDEX, "门槛是 40，不是 80——写死 80 会和规则页打架")
        self.assertNotIn("至少 200 字", INDEX, "草稿门槛是 120 字，不要出现「至少 200 字」")
        self.assertNotIn("至少要 80", INDEX)

    def test_no_stale_duration(self):
        # 「识别文本 1~3 秒」是提取耗时，合法；被点名的是「基础评测 1~3 秒」这类评审耗时。
        for stale in ("不用 Key · 1~3 秒", "耗时 1~3 秒", "通常 1~3 秒", "1~3 秒出结果"):
            self.assertNotIn(stale, INDEX, f"基础评测实测 1~5 秒，不能写「{stale}」")
        self.assertNotIn("15~45 秒给出能改的一页", INDEX,
                         "默认走的是基础评测，首屏不许承诺 15~45 秒")

    def test_no_stale_deployment_claim(self):
        self.assertNotIn("本地应用", INDEX, "同一份页面既跑本机也跑公网，不能写死「本地应用」")
        self.assertIn("applyDeployment", INDEX, "页头要按实际访问地址说「本机运行 / 在线版」")

    def test_version_label_separates_scale_from_product(self):
        self.assertIn("量表 <code>", INDEX, "页面上只出现 v1.8 时，用户会以为那是产品版本")
        self.assertNotIn("· rubric ' +", CHAT, "聊天页也要写清「量表」，不要只写 rubric")
        self.assertIn("量表 ' + (h.rubric_version", CHAT)


class ThresholdSingleSourceTest(unittest.TestCase):
    """页面兜底值必须等于配置真值，否则打开瞬间就自相矛盾。"""

    def test_page_fallback_matches_config(self):
        m = re.search(r"const THIN = \{min_chars:\s*(\d+),\s*advisory_max:\s*(\d+)\}", INDEX)
        self.assertIsNotNone(m, "页面里找不到 THIN 兜底常量")
        cfg = rubric.thin()
        self.assertEqual(int(m.group(1)), cfg["min_chars"])
        self.assertEqual(int(m.group(2)), cfg["advisory_max"])

    def test_page_uses_thin_not_hardcoded(self):
        self.assertIn("THIN.min_chars", INDEX, "客户端预检要用配置值，不能写死数字")
        self.assertTrue((INDEX.count("THIN.min_chars") + INDEX.count("THIN.advisory_max")) >= 2)

    def test_health_exposes_thin(self):
        server_src = (ROOT / "web" / "server.py").read_text(encoding="utf-8")
        self.assertIn('"thin": rubric.thin()', server_src,
                      "页面靠 /api/health 拿真值，少这个字段就只剩下兜底值")


class DownloadContractTest(unittest.TestCase):
    """报告正文承诺「见 .json」，页面就必须给得出来。"""

    def test_json_download_wired(self):
        self.assertIn('id="dlJson"', INDEX, "报告末尾提到了 .json，页面上却没有下载入口")
        self.assertIn("kind=json", INDEX, ".json 按钮要指向真实接口")

    def test_report_endpoint_accepts_json_kind(self):
        server_src = (ROOT / "web" / "server.py").read_text(encoding="utf-8")
        self.assertIn('{"md", "docx", "json"}', server_src, "下载接口要接受 kind=json")


class KitchenSinkTest(unittest.TestCase):
    """几个「用户会问系统坏了」的场景必须有出口。"""

    def test_cold_start_has_feedback(self):
        self.assertIn('id="wake"', INDEX, "唤醒期间不能是纯白屏")
        self.assertIn("正在唤醒服务", INDEX, "超过 20 秒要说明为什么慢")
        self.assertIn("wakeOverlay.start()", INDEX)

    def test_contact_channel_exists(self):
        self.assertIn("github.com/xixi178249/resume-reviewer/issues", INDEX,
                      "全站没有反馈入口，用户只能放弃")

    def test_toolkit_does_not_overlay_form(self):
        self.assertNotIn("position:sticky;bottom:10px", INDEX,
                         "浮动工具条会盖住「目标行业」下拉，已验证点不到")
        self.assertIn(".toolkit{position:relative", INDEX)


if __name__ == "__main__":
    unittest.main(verbosity=2)
