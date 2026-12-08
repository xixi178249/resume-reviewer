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
import check_output  # noqa: E402
import local_engine  # noqa: E402
import review  # noqa: E402


ORIG = "• 负责会员体系，参与订单模块重构，性能提升 60%"
# v2.7.7 评测挖出来的那条残句：长句按逗号切开、结果拼回去，尾巴只剩「搭建」两个字。
RESIDUAL = "负责会员体系日常运营，搭建"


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


class RewriteCompletenessTest(unittest.TestCase):
    """v2.7.7 评测第 2 条：改写必须是一句读得通的话，残句、拼接痕迹都不算合格。

    这道校验是「最后一道闸」：引擎那边切点找不到就宁可少产一条，这里负责把外部
    写进来的、老版本留下的残句挡在报告外面。
    """

    def test_residual_sentence_is_rejected(self):
        ok, why = check_output.rewrite_is_complete(RESIDUAL)
        self.assertFalse(ok, "「负责会员体系日常运营，搭建」是残句，必须判不合格")
        self.assertIn("搭建", why, "不合格原因要能指出断在哪半截，光说「不合格」没法排查")

    def test_complete_sentences_are_accepted(self):
        self.assertTrue(check_output.rewrite_is_complete("负责会员体系，覆盖分层与权益。")[0])
        self.assertTrue(check_output.rewrite_is_complete("用 Python 做数据清洗。接口共 32 个。")[0])
        # 6 个字但有谓语：是完整的短句，不能因为「短」就判死（否则「信息极少」的简历没改写可用）
        self.assertTrue(check_output.rewrite_is_complete("负责会员体系。")[0])

    def test_glued_punctuation_is_rejected(self):
        self.assertFalse(check_output.rewrite_is_complete("负责会员体系，，参与订单模块重构。")[0],
                         "连续逗号是两段话硬拼的痕迹")
        self.assertFalse(check_output.rewrite_is_complete("负责会员体系。。参与订单模块重构。")[0],
                         "连续句号同样是拼接痕迹")

    def test_dangling_ending_is_rejected(self):
        self.assertFalse(check_output.rewrite_is_complete("负责会员体系，参与订单模块重构并且")[0],
                         "以「并且」结尾说明话没说完")
        self.assertFalse(check_output.rewrite_is_complete("负责会员体系，参与订单模块重构，")[0],
                         "以逗号结尾说明话没说完")
        self.assertFalse(check_output.rewrite_is_complete("负责会员体系的")[0],
                         "以「的」结尾是断尾")

    def test_empty_or_fragment_is_rejected(self):
        self.assertFalse(check_output.rewrite_is_complete("")[0], "空串不能算合格改写")
        self.assertFalse(check_output.rewrite_is_complete("   ")[0], "只有空白不能算合格改写")
        self.assertFalse(check_output.rewrite_is_complete("会员体系")[0],
                         "光一个名词短语没有谓语，读不成一句话")


LONG_SENTENCE_RESUME = """孙十
手机 13800000000 | 邮箱 sunshi@example.com
求职意向：后端开发实习生

项目经历
订单中台 2025.01 - 2025.06
- 负责订单中台的核心链路重构，拆分下单与履约两个子域，下单接口 P99 从 480ms 降到 160ms，大促期间峰值 QPS 从 1200 提升到 3500
- 参与会员权益配置平台建设，把权益规则从硬编码迁到配置中心，新增活动上线时间从 3 天缩短到 4 小时，覆盖 12 个业务方
- 使用 Python 编写对账脚本，每天自动核对订单与支付流水，把人工对账从 2 小时压到 10 分钟
"""

NO_CUT_RESUME = """吴十
技能：Python、SQL

项目经历
会员中心 2024.01 - 2024.06
- 负责会员体系日常运营，搭建
"""

CHECK_RESUME = """孙十一
求职意向：后端开发实习生

项目经历
校园会员系统 2024.09 - 2025.01
- 负责会员体系，日活 3000
- 参与订单模块重构，性能提升 60%
- 用 Python 做过数据清洗
- 负责会员体系日常运营，搭建
"""


class EngineCompletenessTest(unittest.TestCase):
    """规则引擎自己产出的改写也得过同一道闸：切不出两个完整分句就不产这条。"""

    def test_long_sentence_resume_emits_only_complete_rewrites(self):
        doc = local_engine.build(LONG_SENTENCE_RESUME, "后端开发工程师")
        self.assertGreaterEqual(len(doc["rewrites"]), 2, "长句简历至少要给出 2 条改写")
        for rw in doc["rewrites"]:
            ok, why = check_output.rewrite_is_complete(rw["rewritten"])
            self.assertTrue(ok, f"引擎产出了读不通的改写：{rw['rewritten']!r}（{why}）")
            self.assertTrue(rw["rewritten"].rstrip().endswith("。"),
                            f"改写没以句号收尾：{rw['rewritten']!r}")
            self.assertTrue(check_output.REWRITE_VERBS.search(rw["rewritten"]),
                            f"改写里找不到谓语动作，像半句话：{rw['rewritten']!r}")
            self.assertIn(check_output.canon(rw["original"]),
                          check_output.canon(LONG_SENTENCE_RESUME),
                          f"待改的原句不在简历里：{rw['original']!r}")

    def test_uncuttable_line_gets_no_residual(self):
        doc = local_engine.build(NO_CUT_RESUME, "后端开发工程师")
        # 这一句怎么切都是残句：允许少一条改写，但不许出现半截话
        self.assertNotIn(RESIDUAL, [r["rewritten"] for r in doc["rewrites"]])
        for rw in doc["rewrites"]:
            self.assertTrue(check_output.rewrite_is_complete(rw["rewritten"])[0],
                            f"不可切的长句还是漏进了改写：{rw['rewritten']!r}")
        self.assertLessEqual(len(doc["rewrites"]), 1, "切不出完整句就该少给，不能硬凑一条残句")

    def test_check_drops_incomplete_rewrite_and_warns(self):
        doc = local_engine.build(CHECK_RESUME, "后端开发工程师")
        doc["rewrites"].append({
            "section": "经历", "original": "- " + RESIDUAL, "rewritten": RESIDUAL,
            "rationale": "测试", "fact_delta": "wording", "needs_user_confirm": False,
            "questions": ["这条经历里你具体做成了什么？"],
        })
        res = check_output.check(doc, CHECK_RESUME)
        self.assertNotIn(RESIDUAL, [r["rewritten"] for r in doc["rewrites"]],
                         "不合格的改写必须从结果里剔除，不能只给 warning")
        self.assertEqual(res["stats"].get("rewrites_dropped"), 1)
        self.assertTrue(any("剔除了 1 条" in w for w in res["warnings"]),
                        "剔除要留一条 warning 说明原因，否则用户不知道少了什么")
        self.assertEqual(res["stats"]["rewrites"], len(doc["rewrites"]))


class IncompleteGuardInReportTest(unittest.TestCase):
    """报告侧（建议区 + 可直接复制区）同样不许出现残句。"""

    def test_select_rewrites_drops_incomplete(self):
        doc = {"rewrites": [
            _rw("负责会员体系", RESIDUAL),
            _rw("用 Python 做过数据清洗", "用 Python 做数据清洗。"),
        ]}
        picked, dropped = review.select_rewrites(doc, resume="负责会员体系\n用 Python 做过数据清洗")
        self.assertEqual(len(picked), 1, "残句必须撤下，只留读得通的那条")
        self.assertEqual(dropped, 1)

    def test_paste_lines_never_contains_residual(self):
        doc = {"rewrites": [
            _rw("负责会员体系", RESIDUAL),
            _rw("用 Python 做过数据清洗", "用 Python 做数据清洗。"),
        ]}
        lines = review.paste_lines(doc, resume="负责会员体系\n用 Python 做过数据清洗")
        self.assertEqual(lines, ["用 Python 做数据清洗。"])
        self.assertFalse(any("搭建" in line for line in lines),
                         "可直接复制区不能出现残句")


if __name__ == "__main__":
    unittest.main(verbosity=2)
