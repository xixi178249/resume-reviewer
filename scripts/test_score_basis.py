"""算分口径：总分、复算行、下载的 JSON 必须是同一套权重。

为什么单独有这个套件：v2.8.0 出现过「总分 41 / 复算 42」同时显示的事故。
根因不是精度，而是两条路径各查了一次配置——门禁算分时 doc 里还没有 industry，
用了通用权重；报告渲染时 doc 里已经有 industry，用了行业权重。

这个套件钉三件事：
1. 门禁必须收 industry，并按它算分、写 weights_used；
2. run_reviews 必须把它透传下去（否则线上大模型链路又回到通用权重）；
3. 报告里的复算行与 JSON 的 overall_score 必须逐字对得上。
"""

from __future__ import annotations

import copy
import unittest
from pathlib import Path
from unittest import mock

import check_output as co
import quality_gate
import review
import rubric
import run_eval

RESUME = (
    "张伟\n电话：13800000000\n邮箱：zhangwei@example.com\n"
    "教育背景：某大学 计算机 本科 2022-2026\n"
    "实习经历：在某某科技实习，负责订单模块重构，接口从 12 个减到 4 个，"
    "平均响应从 800ms 降到 210ms。\n"
    "技能：Python、SQL、数据分析"
)


def _raw(generic: bool = True) -> dict:
    """一份完整的模型输出；把总分与档位按**通用**权重对齐，模拟老行为。"""
    doc = run_eval.mock_review("算分口径", {}, RESUME)
    if generic:
        score = round(
            sum(doc["dimension_scores"][k]["score"] * co.WEIGHTS[k] for k in co.WEIGHTS) * 20
        )
        doc["overall_score"] = score
        doc["verdict"] = co.expected_verdict(score)
    return doc


def _want(dim_scores: dict, industry: str) -> int:
    w = rubric.weights_for(industry) if industry else co.WEIGHTS
    return round(sum(dim_scores[k]["score"] * w[k] for k in co.WEIGHTS) * 20)


class GateTakesIndustryTest(unittest.TestCase):
    def test_signature_has_industry(self) -> None:
        # 只要这个形参被删掉，线上就会立刻退回「41 vs 42」，所以钉住它
        self.assertIn("industry", quality_gate.evaluate.__code__.co_varnames)
        self.assertIn("industry", review.run_reviews.__code__.co_varnames)

    def test_gate_scores_with_industry(self) -> None:
        raw = _raw()
        raw.pop("industry", None)
        q = quality_gate.evaluate(raw, RESUME, industry="design")
        self.assertTrue(q["eligible"], q["blockers"])
        doc = q["doc"]
        self.assertEqual(doc["industry"], "design")
        self.assertEqual(doc["overall_score"], _want(doc["dimension_scores"], "design"))
        # 设计档把结构权重抬到 27%，与通用的 15% 不同；分数必须真的变了
        self.assertNotEqual(
            doc["overall_score"],
            _want(doc["dimension_scores"], ""),
            "设计权重与通用权重算出了同一个分，这个用例失去意义",
        )

    def test_gate_records_weights_used(self) -> None:
        q = quality_gate.evaluate(_raw(), RESUME, industry="ai_product")
        wu = q["doc"]["weights_used"]
        self.assertEqual(set(wu), set(co.WEIGHTS))
        for key, value in rubric.weights_for("ai_product").items():
            self.assertAlmostEqual(wu[key], value, places=6)

    def test_unknown_industry_falls_back_without_crash(self) -> None:
        raw = _raw()
        raw.pop("industry", None)
        q = quality_gate.evaluate(raw, RESUME, industry="不存在的行业")
        doc = q["doc"]
        self.assertEqual(doc["overall_score"], _want(doc["dimension_scores"], ""))
        self.assertEqual({k: round(v, 6) for k, v in co.WEIGHTS.items()},
                         {k: round(float(v), 6) for k, v in doc["weights_used"].items()})


class RunReviewsThreadsIndustryTest(unittest.TestCase):
    def test_selected_doc_uses_industry_weights(self) -> None:
        raw = _raw()
        raw.pop("industry", None)
        # repeat=1 时 run_reviews 会补一次调用（互为备份），所以给两份
        with mock.patch.object(
            review.run_eval, "call_llm", side_effect=[copy.deepcopy(raw), copy.deepcopy(raw)]
        ):
            doc, scores, quality = review.run_reviews(
                "prompt", [], 1, resume=RESUME, industry="finance"
            )
        self.assertTrue(quality["eligible"], quality["blockers"])
        self.assertEqual(doc["industry"], "finance")
        self.assertEqual(doc["overall_score"], _want(doc["dimension_scores"], "finance"))
        # repeat=1 会补一次调用，两份候选同分；全部按行业权重算
        self.assertEqual(set(scores), {doc["overall_score"]})

    def test_empty_industry_keeps_generic(self) -> None:
        raw = _raw()
        raw.pop("industry", None)
        with mock.patch.object(
            review.run_eval, "call_llm", side_effect=[copy.deepcopy(raw), copy.deepcopy(raw)]
        ):
            doc, _scores, _quality = review.run_reviews("prompt", [], 1, resume=RESUME)
        self.assertEqual(doc["overall_score"], _want(doc["dimension_scores"], ""))
        self.assertNotIn("industry", doc)


class ReportMatchesJsonTest(unittest.TestCase):
    def _render(self, industry: str) -> tuple[dict, str]:
        raw = _raw()
        raw.pop("industry", None)
        q = quality_gate.evaluate(raw, RESUME, industry=industry)
        self.assertTrue(q["eligible"], q["blockers"])
        md = review.render(
            q["doc"], Path("算分用例.txt"), "AI 产品实习", [], [], resume=RESUME,
            quality=q,
        )
        return q["doc"], md

    def test_recompute_line_agrees_with_total(self) -> None:
        doc, md = self._render("ai_product")
        line = next(x for x in md.split("\n") if x.startswith("> 复算："))
        self.assertIn("与你看到的总分一致", line)
        self.assertNotIn("不一致", line)
        self.assertIn(f"→ {doc['overall_score']} 分", line)

    def test_json_total_equals_render_total(self) -> None:
        doc, md = self._render("design")
        # 下载的 JSON 与报告页必须是同一个数；不是「差不多」
        self.assertIn(f"## 结论：{doc['overall_score']} / 100", md)

    def test_dimension_section_prefers_weights_used(self) -> None:
        # 即便有人事后改 doc["industry"]，复算仍按算分时记下的 weights_used，
        # 否则又会出现「改一个字段，报告自己和自己打架」
        doc, _md = self._render("finance")
        mutated = copy.deepcopy(doc)
        mutated["industry"] = "design"
        text = "\n".join(review._dimension_section(mutated))
        self.assertIn("与你看到的总分一致", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
