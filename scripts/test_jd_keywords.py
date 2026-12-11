"""JD 关键词抽取与覆盖度：只认「这岗要什么」，不把介词和套话算进去。

起因：最早用纯 n-gram，把「熟悉大模」「岗位要求」这种碎片也当成关键词，
用户看到的「缺这些词」清单等于噪声。这个套件钉住三件事：
- 词表命中优先，英文/数字词按词边界，重复片段兜底；
- 停用词与跨词碎片不许出现；
- 覆盖度只做展示，值域 [0,1]，hits/gaps 与关键词集合自洽。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import jd_keywords  # noqa: E402

JD = """岗位职责：负责大模型应用的产品设计，搭建评测集与评测口径；
与算法、工程、运营跨部门协作推进落地。
任职要求：熟悉 Prompt 设计与评测方法；具备数据分析能力，熟练使用 SQL；
有从 0 到 1 的产品经验；A/B 测试经验优先。"""

RESUME = """求职意向：产品经理
项目：会员权益配置平台，把权益规则从硬编码迁到配置中心，活动上线从 3 天缩短到 4 小时
技能：SQL、Python、Axure、数据分析
"""


class ExtractTest(unittest.TestCase):
    def test_known_terms_are_extracted(self):
        terms = jd_keywords.extract(JD)
        for want in ("大模型", "评测集", "数据分析", "SQL"):
            self.assertIn(want, terms, f"{want} 该被抽出来，实际：{terms}")

    def test_no_stopwords_or_fragments(self):
        terms = jd_keywords.extract(JD)
        banned = {"岗位", "任职", "要求", "负责", "熟悉", "具备", "优先", "经验"}
        self.assertFalse(banned & set(terms), f"停用词漏进来了：{banned & set(terms)}")
        # 碎片：跨词切出来的「熟悉大模」「岗位要求」这类，长度对但语义不成立
        for t in terms:
            self.assertNotIn("岗位", t, f"碎片：{t}")
            self.assertFalse(t.startswith("熟悉"), f"碎片：{t}")

    def test_limit_is_respected(self):
        self.assertEqual(len(jd_keywords.extract(JD, limit=3)), 3)

    def test_contained_fragments_collapse_into_the_longer_term(self):
        # 「大模型」在词表里，n-gram 层又会产出「大模」「模型」；界面上不能把同一件事列四遍
        terms = jd_keywords.extract(JD)
        self.assertIn("大模型", terms)
        for short in ("大模", "模型"):
            self.assertNotIn(short, terms, f"{short} 已被「大模型」包含，不该单独列一条：{terms}")

    def test_empty_input_returns_empty(self):
        self.assertEqual(jd_keywords.extract(""), [])
        self.assertEqual(jd_keywords.extract("   \n "), [])

    def test_english_terms_keep_their_shape(self):
        terms = jd_keywords.extract("要求会 Prompt 设计，熟悉 A/B 测试与 SQL 调优")
        lowered = {t.lower() for t in terms}
        self.assertTrue({"prompt", "sql"} & lowered, terms)


class CompareTest(unittest.TestCase):
    def test_hits_and_gaps_are_disjoint_and_cover_total(self):
        out = jd_keywords.compare(JD, RESUME)
        self.assertFalse(set(out["hits"]) & set(out["gaps"]), out)
        self.assertLessEqual(len(out["hits"]) + len(out["gaps"]), out["total"])
        self.assertIn("SQL", out["hits"])
        self.assertIn("大模型", out["gaps"])

    def test_coverage_is_a_ratio(self):
        out = jd_keywords.compare(JD, RESUME)
        self.assertGreaterEqual(out["coverage"], 0.0)
        self.assertLessEqual(out["coverage"], 1.0)
        self.assertAlmostEqual(
            out["coverage"], round(len(out["hits"]) / out["total"], 2),
        )

    def test_empty_resume_means_all_gaps(self):
        out = jd_keywords.compare(JD, "")
        self.assertEqual(out["hits"], [])
        self.assertEqual(len(out["gaps"]), out["total"])

    def test_empty_jd_means_zero_total(self):
        out = jd_keywords.compare("", RESUME)
        self.assertEqual(out["total"], 0)
        self.assertEqual(out["coverage"], 0.0)

    def test_english_matching_uses_word_boundaries(self):
        # 「AI」不该命中「said」这种词里的 ai
        out = jd_keywords.compare("要求 AI 产品经验", "he said hello")
        self.assertNotIn("AI", out["hits"])


if __name__ == "__main__":
    unittest.main()
