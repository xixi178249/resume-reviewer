"""报告层渲染（v2.7.4）：格式徽章只算已评项、改写追问、旧数据兼容。

为什么单独一套：
    外部评测 v2.7.3 点名两件事——
      1) 没有页面图时 format_review.verdict 仍是 risky，徽章却写「格式有风险」，
         等于拿「没看」冒充「看了有问题」；
      2) 改写只给 [待补充] 占位符，用户不知道到底要补什么。
    这套测试钉住渲染层的边界：徽章只看已评项、未评条数能单列、追问能渲染、
    旧数据（没有 questions / 没有 visual_level）不炸也不改口径。

用法：
    python scripts/test_ats_badge.py
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import local_engine as le  # noqa: E402
import review as rv  # noqa: E402
import rubric  # noqa: E402

SAMPLE = """李雷  13800000000  lilei@example.com

教育经历
2021.09—2025.06  某某大学  软件工程  本科

实习经历
2024.06—2024.09  某某科技有限公司  后端开发实习生
负责订单模块重构，把下单接口 P99 从 800ms 降到 210ms

项目经历
校园二手交易平台  后端负责人
用 Python + MySQL 做商品搜索

技能
Python  SQL  Redis  Git
"""


class FormatBadgeTest(unittest.TestCase):
    """徽章：只有真的看过版面才说「有风险」，否则老老实实说「未评」。"""

    def test_all_unassessed_says_unassessed(self):
        badge = rv._format_badge(
            {"verdict": "risky", "visual_level": {"known": False, "checks": []}}
        )
        self.assertIn("未评", badge)
        self.assertNotIn("有风险", badge, "没看过版面就不许说「有风险」")

    def test_assessed_risky_says_risky(self):
        # 故意挑一个非致命项：致命项会升级成 ⛔，那不是这条测试要验的
        item = next(
            i for i in rubric.ats_visual_items()
            if i not in rubric.ats_blocking_items()
        )
        checks = [{"item": item, "ok": False, "note": "两栏"}]
        badge = rv._format_badge(
            {"verdict": "risky", "visual_level": {"known": True, "checks": checks}}
        )
        self.assertEqual(badge, "⚠️ 格式有风险")

    def test_clean_says_clean(self):
        checks = [
            {"item": item, "ok": True, "note": ""}
            for item in rubric.ats_visual_items()
        ]
        badge = rv._format_badge(
            {"verdict": "clean", "visual_level": {"known": True, "checks": checks}}
        )
        self.assertEqual(badge, "✅ 格式没问题")

    def test_blocking_text_evidence_still_reported(self):
        # blocking 必须有文本层证据（没联系方式/乱码/缺章节），不能因为「没图」就不报
        badge = rv._format_badge(
            {"verdict": "blocking", "visual_level": {"known": False, "checks": []}}
        )
        self.assertIn("⛔", badge)

    def test_legacy_result_without_visual_level_uses_verdict(self):
        self.assertEqual(rv._format_badge({"verdict": "risky"}), "⚠️ 格式有风险")
        self.assertEqual(rv._format_badge({"verdict": "clean"}), "✅ 格式没问题")

    def test_empty_format_review(self):
        self.assertEqual(rv._format_badge({}), "")


class UnassessedCountTest(unittest.TestCase):
    """ATS 统计里那个「未评（未发送页面图）N 条」的 N。"""

    def test_without_page_images_all_ten_unassessed(self):
        self.assertEqual(
            rv._format_unassessed({"visual_level": {"known": False, "checks": []}}),
            len(rubric.ats_visual_items()),
        )

    def test_partially_assessed(self):
        checks = [
            {"item": item, "ok": True} for item in rubric.ats_visual_items()[:6]
        ]
        self.assertEqual(
            rv._format_unassessed(
                {"visual_level": {"known": True, "checks": checks}}
            ),
            4,
        )

    def test_legacy_result_reports_zero(self):
        self.assertEqual(rv._format_unassessed({}), 0)


class RewriteQuestionsTest(unittest.TestCase):
    """改写追问：数据里有 questions 就渲染出来，没有就保持旧行为。"""

    @classmethod
    def setUpClass(cls):
        cls.doc = le.build(SAMPLE, "后端开发")

    def _render(self, rewrites):
        doc = dict(self.doc)
        doc["rewrites"] = rewrites
        return rv.render(doc, Path("resume.txt"), "后端开发", ["local"], [])

    def test_questions_rendered_under_rewrite(self):
        md = self._render([
            {
                "section": "实习经历",
                "original": "负责订单模块重构",
                "rewritten": "重构订单模块，缩短下单接口响应时间",
                "rationale": "把职责写成结果",
                "fact_delta": "none",
                "needs_user_confirm": False,
                "questions": [
                    "这套体系上线后，哪两个指标动了？之前多少、之后多少？",
                    "这两个指标是你自己测的，还是别人给你的？",
                ],
            }
        ])
        self.assertIn("- 还需要你补一句：", md)
        self.assertIn("哪两个指标动了", md)
        self.assertIn("还是别人给你的", md)

    def test_without_questions_keeps_old_placeholder_warning(self):
        md = self._render([
            {
                "section": "实习经历",
                "original": "负责订单模块重构",
                "rewritten": "重构订单模块，[待补充：具体耗时]",
                "rationale": "先留框架",
                "fact_delta": "none",
                "needs_user_confirm": False,
            }
        ])
        self.assertNotIn("还需要你补一句", md, "没有 questions 时不要凭空生成追问")
        self.assertIn("这条还有待补充事实", md, "旧的占位符提醒不能删")


if __name__ == "__main__":
    unittest.main(verbosity=2)
