"""改写守卫：只截取原句一部分的「改写」不能进报告，更不能进「可直接复制」。

为什么要单独一个套件（v2.7.4）：
  线上实测到模型把「负责会员体系，参与订单模块重构，性能提升 60%」
  「改写」成「负责会员体系」——句子变短了，但删掉了两段经历和唯一的数字。
  旧守卫只看「有没有新增数字」，于是这种删事实的写法一路进了
  「可直接复制的改写片段」，用户一键粘回简历就是自毁。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import review  # noqa: E402


ORIG = "• 负责会员体系，参与订单模块重构，性能提升 60%"


def _rw(original: str, rewritten: str, **kw) -> dict:
    base = {
        "section": "经历",
        "original": original,
        "rewritten": rewritten,
        "rationale": "测试",
        "fact_delta": "wording",
        "needs_user_confirm": False,
    }
    base.update(kw)
    return base


class IsTruncationTest(unittest.TestCase):
    def test_prefix_cut_is_truncation(self):
        self.assertTrue(review.is_truncation(ORIG, "• 负责会员体系"))
        self.assertTrue(review.is_truncation("负责会员体系，参与订单模块重构", "负责会员体系"))

    def test_trailing_punctuation_is_not_truncation(self):
        # 只补了句号/分号，内容没少：不算截断（这是正常断句改写）
        self.assertFalse(review.is_truncation("负责会员体系", "负责会员体系。"))
        self.assertFalse(review.is_truncation("负责会员体系，参与订单模块重构", "负责会员体系，参与订单模块重构。"))

    def test_rewritten_longer_or_equal_is_not_truncation(self):
        self.assertFalse(review.is_truncation("负责会员体系", "负责会员体系，覆盖分层与权益。"))
        self.assertFalse(review.is_truncation("负责会员体系", "负责会员体系"))
        self.assertFalse(review.is_truncation("", "随便"))
        self.assertFalse(review.is_truncation("原句", ""))


class SelectRewritesTest(unittest.TestCase):
    def test_truncation_is_dropped_and_counted(self):
        doc = {"rewrites": [
            _rw(ORIG, "• 负责会员体系"),
            _rw("• 用 Python 做过数据清洗，接口共 32 个", "用 Python 做数据清洗。接口共 32 个。"),
        ]}
        picked, dropped = review.select_rewrites(doc, resume=ORIG + "\n• 用 Python 做过数据清洗，接口共 32 个")
        self.assertEqual(len(picked), 1, "截断的那条必须撤下")
        self.assertEqual(dropped, 1)
        self.assertIn("接口共 32 个", picked[0]["rewritten"])

    def test_fabricated_number_still_dropped(self):
        doc = {"rewrites": [_rw("负责会员体系", "负责会员体系，复购率提升 30%。")]}
        picked, dropped = review.select_rewrites(doc, resume="负责会员体系")
        self.assertEqual(picked, [])
        self.assertEqual(dropped, 1)

    def test_three_item_cap_does_not_claim_extra_as_dropped(self):
        doc = {"rewrites": [_rw(f"原句{i}", f"原句{i}，补充范围。") for i in range(5)]}
        picked, dropped = review.select_rewrites(doc, resume="\n".join(f"原句{i}" for i in range(5)))
        self.assertEqual(len(picked), 3)
        self.assertEqual(dropped, 0, "多出来的第 4、5 条不算「被撤下」，否则等于诬告模型")


class CopyableTest(unittest.TestCase):
    def test_truncation_never_copyable(self):
        self.assertFalse(review.directly_copyable(_rw(ORIG, "• 负责会员体系")))

    def test_placeholder_never_copyable(self):
        self.assertFalse(review.directly_copyable(_rw("负责会员体系", "负责会员体系[待补充：覆盖率]")))

    def test_needs_confirm_never_copyable(self):
        self.assertFalse(review.directly_copyable(_rw(ORIG, "负责会员体系，参与订单模块重构。", needs_user_confirm=True)))

    def test_clean_rewrite_is_copyable(self):
        self.assertTrue(review.directly_copyable(_rw("负责会员体系", "负责会员体系，覆盖分层与权益。")))

    def test_paste_lines_skips_truncated(self):
        doc = {"rewrites": [
            _rw(ORIG, "• 负责会员体系"),
            _rw("• 用 Python 做过数据清洗", "用 Python 做数据清洗。"),
        ]}
        lines = review.paste_lines(doc, resume=ORIG + "\n• 用 Python 做过数据清洗")
        self.assertEqual(lines, ["用 Python 做数据清洗。"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
