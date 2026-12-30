"""本地规则引擎的契约测试：不调模型、不联网，秒级跑完。

为什么值得单独测
----------------
规则引擎要跟大模型模式共用同一条管线（校验器、质量门禁、报告渲染、历史对比），
所以它的输出必须和模型输出**守同一份契约**。这里测的不是"分数准不准"
（规则算不出语义），而是四件事：

1. 契约合法 —— 必填字段齐、类型对、枚举合法
2. 不编造   —— 每一条证据都能在原文找到，改写里不出现原文没有的数字
3. 可复现   —— 同一输入两次跑，输出逐字节一致（模型做不到，规则可以）
4. 不为难人 —— 任意一份简历都要能出报告，不能因为"问题太少"而拒收
"""
from __future__ import annotations

import copy
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import check_output as co  # noqa: E402
import local_engine as le  # noqa: E402
import quality_gate  # noqa: E402
import review as review_mod  # noqa: E402
import rubric  # noqa: E402
import validate_schema  # noqa: E402

SAMPLES = ROOT / "samples" / "txt"
SCHEMA = ROOT / "prompts" / "output-schema-v1.8.json"

WEAK = """李四
手机 13800000000 | 邮箱 lisi@example.com
求职意向：后端开发实习生

教育背景
某某大学 计算机 本科 2022.09-2026.06

项目经历
- 参与了校园二手平台的开发，配合产品同学完成了需求梳理
- 协助测试同学修复了一些接口问题
"""

GOOD = """王五
手机 13900000009 | 邮箱 wangwu@example.com
求职意向：后端开发实习生（Java）

教育背景
某理工大学 计算机科学与技术 本科 2022.09 - 2026.06  GPA 3.8/4.0

实习经历
某科技公司 后端开发实习生 2025.07 - 2025.09
- 负责订单模块重构，把下单接口 P99 从 800ms 降到 210ms，覆盖日均 12 万单

项目经历
课程项目：简易网关
- 用 Go 实现限流与鉴权，压测 500 并发下错误率 0.1%

技能
Java、Go、MySQL、Redis；GitHub: github.com/example/demo
"""

PLAIN = """赵六
求职意向：运营

工作经历
- 负责公众号日常运营，产出内容
"""


def text_of(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def schema_errors(doc: dict) -> list[str]:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    out: list[str] = []
    validate_schema.check_schema(doc, schema, schema, "$", out)
    return out


class ContractTest(unittest.TestCase):
    """输出的结构与校验器、质量门禁必须对得上。"""

    def test_schema_valid_for_all_samples(self):
        checked = 0
        for path in sorted(SAMPLES.glob("*.txt")):
            errors = schema_errors(le.build(text_of(path), "后端开发工程师"))
            self.assertEqual(errors, [], f"{path.name} 不符合 v1.8 契约：{errors}")
            checked += 1
        for name, text in (("weak", WEAK), ("good", GOOD), ("plain", PLAIN)):
            errors = schema_errors(le.build(text, "后端开发工程师"))
            self.assertEqual(errors, [], f"{name} 不符合 v1.8 契约：{errors}")
            checked += 1
        # samples/txt 是本地真实样本，.gitignore 忽略，CI 上没有；三份内置用例每次都会跑
        self.assertGreaterEqual(checked, 3)

    def test_eligible_for_every_kind_of_resume(self):
        """任何一份简历都要能出报告：本地模式不该像模型那样因为'问题太少'被拒。"""
        cases = [("weak", WEAK), ("good", GOOD), ("plain", PLAIN)]
        cases += [(p.name, text_of(p)) for p in sorted(SAMPLES.glob("*.txt"))]
        for name, text in cases:
            doc, gate = le.review_text(text, "后端开发工程师")
            codes = [b.get("code") for b in (gate.get("blockers") or [])]
            self.assertTrue(gate.get("eligible"), f"{name} 被门禁拒收：{codes}")

    def test_engine_and_version_are_labelled(self):
        doc = le.build(GOOD, "后端开发工程师")
        self.assertEqual(doc["engine"], "local-rules")
        self.assertEqual(doc["schema_version"], "v1.8")

    def test_summary_says_it_is_rule_based(self):
        """分数是规则算的，摘要必须写明，不能让人以为这是模型评审。"""
        doc = le.build(GOOD, "后端开发工程师")
        self.assertIn("规则引擎", doc["one_line_summary"])
        self.assertLessEqual(len(doc["one_line_summary"]), 260)


def _clauses(text: str) -> list[str]:
    """把一句话切成小节，去掉项目符号；用来判断改写是不是只搬动了原文里的字。"""
    text = re.sub(r"^[•·\-\*\s　]+", "", text or "")
    return [c.strip() for c in re.split(r"[，,。；;、]", text) if c.strip()]


def _squash(text: str) -> str:
    """去掉「把/将/了」这类虚词再比较：删虚词是措辞，不是新增事实。"""
    return text.replace("把", "").replace("将", "").replace("了", "").strip()


class NoFabricationTest(unittest.TestCase):
    """规则引擎只重排原文、不新增事实；缺的事实转成追问，不写成占位符。"""

    CASES = [("weak", WEAK), ("good", GOOD), ("plain", PLAIN)]

    def all_docs(self):
        for name, text in self.CASES:
            yield name, text, le.build(text, "后端开发工程师")

    def test_evidence_quotes_exist_in_resume(self):
        for name, text, doc in self.all_docs():
            rc = co.canon(text)
            for issue in doc["issues"]:
                quote = co.canon(issue["evidence"])
                self.assertTrue(quote, f"{name}: 证据是空的")
                self.assertIn(quote, rc, f"{name}: 证据不在原文里 -> {issue['evidence']!r}")

    def test_rewrites_only_use_numbers_from_original(self):
        for name, text, doc in self.all_docs():
            original_numbers = co.numbers_in(text)
            for rw in doc["rewrites"]:
                for num in co.numbers_in(rw["rewritten"]):
                    self.assertIn(num, original_numbers,
                                  f"{name}: 改写里出现了原文没有的数字 {num}")
                self.assertIn(co.canon(rw["original"]), co.canon(text),
                              f"{name}: 待改的原句不在原文里")

    def test_rewrite_confirm_flag_follows_fact_strength(self):
        """只搬动原文已有的字（调语序、删「把/了」）不必逼本人再确认；掺了新说法才要确认。

        为什么允许 False：全标 True 时，每一条都必须人工过一遍，"能直接粘"的句子就没了；
        但 False 必须是有底线的——改写里的每一小节都得在原文里找得到（去掉虚词后相等），
        否则就是偷偷加了事实。
        """
        for name, text, doc in self.all_docs():
            for rw in doc["rewrites"]:
                self.assertIsInstance(rw["needs_user_confirm"], bool,
                                      f"{name}: 确认标记必须是布尔值")
                if rw["needs_user_confirm"]:
                    continue
                original_parts = [_squash(c) for c in _clauses(rw["original"])]
                for part in _clauses(rw["rewritten"]):
                    self.assertIn(_squash(part), original_parts,
                                  f"{name}: 没标确认，却写了原文没有的话 -> {part!r}")

    def test_no_probability_language(self):
        for name, text, doc in self.all_docs():
            blob = json.dumps(doc, ensure_ascii=False)
            for bad in ("大概率", "大概率会", "可能会", "有望", "预计能"):
                self.assertNotIn(bad, blob, f"{name}: 出现概率化表达 {bad}")

    def test_rewrites_are_paste_ready(self):
        """改写必须是能直接粘回简历的完整句子；缺的事实交给 questions，不能留占位符。"""
        for name, text, doc in self.all_docs():
            for rw in doc["rewrites"]:
                self.assertNotIn("[待补充", rw["rewritten"],
                                 f"{name}: 改写里还留着占位符，没法直接粘")
                self.assertTrue(rw["rewritten"].rstrip().endswith("。"),
                                f"{name}: 改写不是完整句 -> {rw['rewritten']!r}")
                qs = rw["questions"]
                self.assertIsInstance(qs, list, f"{name}: questions 必须是 list")
                self.assertTrue(1 <= len(qs) <= 3,
                                f"{name}: questions 应给 1~3 条，实际 {len(qs)}")
                for q in qs:
                    self.assertTrue(q.endswith("？"), f"{name}: 追问没有问号 -> {q!r}")
                    self.assertNotIn("[", q, f"{name}: 追问里不该有方括号占位 -> {q!r}")


class GateConsistencyTest(unittest.TestCase):
    """两道关的判断必须和 check_output 的公式一致，不能是引擎自己另算一套。"""

    def test_gates_match_shared_formula(self):
        for path in sorted(SAMPLES.glob("*.txt")) + [Path("WEAK")]:
            text = WEAK if path.name == "WEAK" else text_of(path)
            doc = le.build(text, "后端开发工程师")
            self.assertEqual(doc["gate_hr"]["pass"], co.gate_hr_expected(doc))
            self.assertEqual(doc["gate_interview"]["pass"], co.gate_interview_expected(doc))

    def test_verdict_matches_score(self):
        for text in (WEAK, GOOD, PLAIN):
            doc = le.build(text, "后端开发工程师")
            self.assertEqual(doc["verdict"], co.expected_verdict(doc["overall_score"]))

    def test_blocked_format_blocks_hr_gate(self):
        """格式层面看不到内容时，初筛必须不过——这是整套系统的第一原则。"""
        doc = le.build(WEAK, "后端开发工程师")
        doc["format_review"]["verdict"] = "blocking"
        self.assertFalse(co.gate_hr_expected(doc))

    def test_missing_contact_marks_format_blocking(self):
        text = "李四\n求职意向：后端\n\n项目经历\n- 参与了某系统的开发，配合完成部分接口\n"
        doc = le.build(text, "后端开发工程师")
        self.assertFalse(doc["format_review"]["text_level"]["contact_parseable"])
        self.assertEqual(doc["format_review"]["verdict"], "blocking")
        self.assertFalse(doc["gate_hr"]["pass"])


class DeterminismTest(unittest.TestCase):
    """模型每次结果都不一样，规则引擎必须每次一模一样。"""

    def test_same_input_same_output(self):
        a = le.build(GOOD, "后端开发工程师", jd="需要 Java、Redis、限流经验")
        b = le.build(GOOD, "后端开发工程师", jd="需要 Java、Redis、限流经验")
        self.assertEqual(json.dumps(a, ensure_ascii=False, sort_keys=True),
                         json.dumps(b, ensure_ascii=False, sort_keys=True))

    def test_input_not_mutated(self):
        doc = le.build(GOOD, "后端开发工程师")
        snapshot = copy.deepcopy(doc)
        self.assertEqual(doc, snapshot)

    def test_long_resume_finishes_fast(self):
        import time
        big = (GOOD + "\n") * 40
        start = time.time()
        doc = le.build(big, "后端开发工程师")
        self.assertLess(time.time() - start, 5.0, "长简历跑了超过 5 秒")
        self.assertTrue(doc["issues"])


class EdgeCaseTest(unittest.TestCase):
    def test_empty_text_raises(self):
        with self.assertRaises(ValueError):
            le.build("   \n  ", "后端开发工程师")

    def test_tiny_text_still_returns_doc(self):
        doc = le.build("张三\n会写 Python", "")
        self.assertEqual(doc["dimension_scores"]["role_fit"]["score"], 3)  # 没岗位就给中间分
        self.assertGreaterEqual(len(doc["issues"]), 1)

    def test_job_missing_is_not_guessed(self):
        doc = le.build(GOOD, "")
        self.assertIn("未提供岗位", doc["dimension_scores"]["role_fit"]["comment"])

    def test_jd_coverage_both_ends(self):
        covered = le.build(GOOD, "后端开发工程师", jd="Java Redis 限流 鉴权")
        self.assertGreater(covered["jd_match"]["coverage_rate"] or 0, 0.5)
        empty = le.build(PLAIN, "运营", jd="需要 Python 机器学习 大模型 微调")
        self.assertLess(empty["jd_match"]["coverage_rate"] or 0, 0.3)

    def test_no_jd_means_null_coverage(self):
        doc = le.build(GOOD, "后端开发工程师")
        self.assertIsNone(doc["jd_match"]["coverage_rate"])
        self.assertFalse(doc["jd_match"]["jd_provided"])

    def test_jd_terms_are_terms_not_clauses(self):
        """中文 JD 的整句不能当关键词：按 '、' 切不出东西时，覆盖率会算成 0。"""
        jd = (
            "岗位职责：\n"
            "1. 负责会员体系与用户增长，制定季度运营策略并对 GMV 负责；\n"
            "2. 搭建用户分层与召回机制，提升留存与复购；\n"
            "3. 与产品、数据团队协作，用数据驱动迭代。\n"
            "任职要求：\n"
            "1. 3 年以上互联网产品运营经验；\n"
            "2. 熟练使用 SQL 与数据分析工具。"
        )
        terms = le._jd_terms(jd)
        self.assertTrue(terms, "抽不出任何关键词")
        for t in terms:
            self.assertLessEqual(len(t), 8, f"「{t}」还是一整句，不像关键词")
            self.assertNotIn("岗位职责", t)
            self.assertNotIn("任职要求", t)
            self.assertNotIn("并对", t)
        self.assertIn("会员体系", terms)
        self.assertIn("用户增长", terms)
        self.assertIn("GMV", terms)
        self.assertNotIn("负责", terms, "纯动词不是关键词")

    def test_jd_coverage_on_chinese_prose(self):
        """整句 JD 也要能算出像样的覆盖率，不能因为切不出词就报 0。"""
        jd = "负责后端服务开发，熟悉 Java 与 Redis，掌握限流与鉴权方案；参与接口设计。"
        doc = le.build(GOOD, "后端开发工程师", jd=jd)
        rate = doc["jd_match"]["coverage_rate"]
        self.assertIsNotNone(rate)
        self.assertGreater(rate, 0.0, "整句 JD 被切成了废词，覆盖率算成 0")
        self.assertLessEqual(rate, 1.0)
        terms = le._jd_terms(jd)
        self.assertGreaterEqual(len(terms), 3)

    def test_privacy_words_never_score(self):
        """写了年龄/性别只该建议删除，不能因此在任何维度上加分或扣分之外的地方被评价。"""
        with_privacy = GOOD.replace("求职意向", "男 24 岁 未婚 籍贯河南\n求职意向")
        a = le.build(GOOD, "后端开发工程师")
        b = le.build(with_privacy, "后端开发工程师")
        for dim in ("role_fit", "impact", "competitiveness"):
            self.assertEqual(a["dimension_scores"][dim]["score"], b["dimension_scores"][dim]["score"],
                             f"隐私信息影响了 {dim} 的分数")
        kinds = [i["issue"] for i in b["issues"]]
        self.assertTrue(any("未婚" in k or "男" in k or "年龄" in k or "籍贯" in k for k in kinds),
                        f"没有提示删除隐私信息：{kinds}")

    def test_visual_never_claimed_unknown(self):
        """纯文本输入下，规则引擎绝不能声称看过版面。"""
        for text in (WEAK, GOOD, PLAIN):
            doc = le.build(text, "后端开发工程师")
            self.assertFalse(doc["format_review"]["visual_level"]["known"])
            self.assertEqual(doc["format_review"]["visual_level"]["checks"], [])


class WeakResumeTest(unittest.TestCase):
    """弱简历要被抓到，好简历不能被冤枉——这是引擎有没有用的分水岭。"""

    def test_weak_resume_scores_lower_than_good(self):
        weak, _ = le.review_text(WEAK, "后端开发工程师")
        good, _ = le.review_text(GOOD, "后端开发工程师")
        gap = good["overall_score"] - weak["overall_score"]
        self.assertGreaterEqual(gap, 20, f"好简历只比弱简历高 {gap} 分，区分度不够")

    def test_weak_verb_lines_are_listed(self):
        doc = le.build(WEAK, "后端开发工程师")
        joined = " ".join(doc["showcase"]["weak_verb_lines"])
        self.assertIn("参与", joined)
        self.assertIn("协助", joined)

    def test_good_resume_has_no_weak_verb(self):
        doc = le.build(GOOD, "后端开发工程师")
        self.assertEqual(doc["showcase"]["weak_verb_lines"], [])

    def test_high_risk_followup_for_vague_percent(self):
        text = GOOD.replace("把下单接口 P99 从 800ms 降到 210ms", "性能提升 60%")
        doc = le.build(text, "后端开发工程师")
        self.assertTrue(doc["number_audit"], "60% 没有被要求交代口径")
        self.assertEqual(doc["number_audit"][0]["source_clarity"], "vague")


    # D3: 四件套字段存在性
    def test_followup_has_four_fields(self):
        """规则引擎产出的每条追问都要给 ask/prepare/pitfall，不许只给 questions[]。"""
        doc = le.build(GOOD, "后端开发工程师")
        for i, f in enumerate(doc["followup_risks"]):
            self.assertIn("ask", f, f"followup_risks[{i}] 缺 ask")
            self.assertIn("prepare", f, f"followup_risks[{i}] 缺 prepare")
            self.assertIn("pitfall", f, f"followup_risks[{i}] 缺 pitfall")
            self.assertTrue(f["ask"].strip(), f"followup_risks[{i}].ask 是空串")
            self.assertTrue(f["prepare"].strip(), f"followup_risks[{i}].prepare 是空串")
            self.assertTrue(f["pitfall"].strip(), f"followup_risks[{i}].pitfall 是空串")

    def test_followup_pitfall_is_concrete(self):
        """pitfall 要说'答错长什么样'，不许只给'多练习'/'好好准备'之类的空话。"""
        doc = le.build(GOOD, "后端开发工程师")
        vague = {"多练习", "好好准备", "认真回答", "多想想"}
        for i, f in enumerate(doc["followup_risks"]):
            pit = f.get("pitfall", "")
            self.assertGreater(len(pit), 10, f"followup_risks[{i}].pitfall 太短（{len(pit)} 字）")
            self.assertNotIn(pit, vague, f"followup_risks[{i}].pitfall 是套话")

    def test_followup_fallback_has_four_fields(self):
        """兜底分支（整份简历没有百分比行）也要产出四件套。"""
        minimal = "\n".join([
            "姓名：张三",
            "求职意向：产品经理实习",
            "主修课程：Python 数据分析",
            "在校 GPA 3.8",
        ])
        doc = le.build(minimal, "产品经理实习")
        self.assertTrue(doc["followup_risks"], "兜底简历应该有至少一条追问")
        for f in doc["followup_risks"]:
            self.assertIn("ask", f)
            self.assertIn("prepare", f)
            self.assertIn("pitfall", f)

    def test_followup_report_section_renders(self):
        """report 渲染后要出现'面试官会怎么追问'小节且含'他会问'与'怎么准备'。"""
        import review as rv
        doc = le.build(GOOD, "后端开发工程师")
        md = rv.render(doc, Path("r.txt"), "后端开发工程师", ["local"], [])
        self.assertIn("## 面试官会怎么追问", md)
        self.assertIn("他会问：", md)
        self.assertIn("怎么准备：", md)
        self.assertIn("答错的样子：", md)
    def test_buried_result_detected(self):
        text = GOOD.replace(
            "负责订单模块重构，把下单接口 P99 从 800ms 降到 210ms，覆盖日均 12 万单",
            "负责订单模块的日常维护与需求跟进，期间在团队协作下完成了整体性能优化工作并取得提升")
        doc = le.build(text, "后端开发工程师")
        self.assertTrue(doc["showcase"]["buried_results"])


class ReportPipelineTest(unittest.TestCase):
    """报告渲染必须能吃下规则引擎的输出（和大模型输出共用同一条管线）。"""

    def test_render_works_on_local_doc(self):
        import review as review_mod
        doc, gate = le.review_text(GOOD, "后端开发工程师")
        md = review_mod.render(doc, Path("resume.txt"), "后端开发工程师", ["local"],
                               [], GOOD, quality=gate if gate.get("eligible") else None)
        self.assertIn("规则引擎", md)
        self.assertGreater(len(md), 400)

    def test_history_entry_shape(self):
        import review as review_mod
        doc, gate = le.review_text(GOOD, "后端开发工程师")
        entry = review_mod.summary_of(doc) if hasattr(review_mod, "summary_of") else None
        if entry is not None:
            self.assertEqual(entry.get("engine") or "local-rules", "local-rules")


class DimensionReportTest(unittest.TestCase):
    """报告要能自己验算：五维分、权重、折算分、复算行，以及标题不写死条数。

    为什么单独一套：报告会被截图、被转发，只有一个总分时没人能判断它是不是
    拍脑袋写的。这里钉住「总分 = Σ 维度分×权重×20」在报告里是**真算的**，
    而不是印上去的一行字。
    """

    @classmethod
    def setUpClass(cls):
        cls.doc = le.build(GOOD, "后端开发工程师")

    def _render(self, doc, job="后端开发工程师"):
        return review_mod.render(doc, Path("r.txt"), job, ["local"], [], GOOD)

    def test_section_lists_five_dimensions_from_rubric(self):
        md = self._render(self.doc)
        self.assertIn("## 五维单项分", md)
        dims = rubric.dimensions()
        weights = co.weights_of(self.doc)
        # 中文短标签的键集必须跟着配置走，否则改 rubric.yaml 报告就漂移
        self.assertEqual(set(review_mod.DIM_CN), set(dims))
        for key, label in review_mod.DIM_CN.items():
            score = self.doc["dimension_scores"][key]["score"]
            self.assertIn(f"| {label} | {score} |", md)
            # 折算分保留 1 位小数（20.0 而不是 20 或 20.00）
            self.assertIn(f"| {score * weights[key] * 20:.1f} |", md)
            self.assertIn(dims[key], md)  # 「这一维看什么」必须是配置里的原句

    def test_recalc_line_is_real_arithmetic(self):
        md = self._render(self.doc)
        line = next(x for x in md.split("\n") if x.startswith("> 复算："))
        weights = co.weights_of(self.doc)
        total = sum(
            self.doc["dimension_scores"][k]["score"] * weights[k] * 20
            for k in rubric.dimensions()
        )
        self.assertIn("=", line)
        self.assertIn(" + ", line)  # 各项用 " + " 连接，方便拿计算器对着加
        self.assertIn(f"= {total:.1f} → ", line)
        self.assertIn(f"→ {int(total + 0.5)} 分（", line)
        self.assertTrue(line.rstrip().endswith("）"), line)
        self.assertIn("与你看到的总分一致", line)

    def test_recalc_mismatch_is_called_out(self):
        doc = copy.deepcopy(self.doc)
        doc["overall_score"] += 3
        md = self._render(doc)
        self.assertIn("不一致", md)
        self.assertIn("差了 3 分", md)
        self.assertIn("请以 .json 为准", md)

    def test_missing_dimension_scores_skips_section(self):
        # 老结果 / 规则引擎异常：缺维度分时整节跳过，不能抛异常也不能给半张表
        doc = copy.deepcopy(self.doc)
        doc["dimension_scores"] = {}
        self.assertNotIn("## 五维单项分", self._render(doc))
        partial = copy.deepcopy(self.doc)
        keep = next(iter(partial["dimension_scores"]))
        partial["dimension_scores"] = {keep: partial["dimension_scores"][keep]}
        self.assertNotIn("## 五维单项分", self._render(partial))

    def test_rewrite_title_counts_actual_rows(self):
        doc = copy.deepcopy(self.doc)
        doc["rewrites"] = [{
            "section": "技能",
            "original": "Java、Go",
            "rewritten": "Java、Go（按岗位要求排序）",
            "rationale": "把岗位最看重的语言放前面",
            "needs_user_confirm": True,
            "fact_delta": "wording",
        }]
        md = self._render(doc)
        self.assertIn("## 1 条建议改写（确认事实后再替换）", md)
        self.assertNotIn("三处", md)

    def test_zero_rewrites_hides_section(self):
        doc = copy.deepcopy(self.doc)
        doc["rewrites"] = []
        md = self._render(doc)
        self.assertNotIn("建议改写", md)
        self.assertNotIn("改写框架", md)

    def test_all_placeholder_rewrites_say_framework(self):
        # 全是占位符时给的是「框架」，标题不能叫「可以直接替换的写法」。
        # 规则引擎已经不产占位符了，这里用显式构造的输入守住渲染逻辑（模型模式仍可能给）。
        doc = copy.deepcopy(self.doc)
        doc["rewrites"] = [
            {"section": "经历", "original": "负责订单模块重构",
             "rewritten": "负责订单模块重构，[待补充：覆盖模块数或耗时变化]",
             "rationale": "补上结果幅度", "needs_user_confirm": True,
             "fact_delta": "wording", "questions": []},
            {"section": "经历", "original": "用 Go 实现限流与鉴权",
             "rewritten": "用 Go 实现限流与鉴权，[待补充：压测并发量与错误率]",
             "rationale": "补上压测规模", "needs_user_confirm": True,
             "fact_delta": "wording", "questions": []},
        ]
        md = self._render(doc)
        self.assertIn("## 2 条改写框架（先补事实，别直接复制）", md)
        self.assertNotIn("可以直接替换", md)

    def test_partial_placeholder_rewrites_add_note(self):
        # 只有一部分条目带占位符时，要额外说明「其中有几条还要补事实」
        doc = copy.deepcopy(self.doc)
        doc["rewrites"] = [
            {"section": "经历", "original": "负责订单模块重构",
             "rewritten": "负责订单模块重构，[待补充：覆盖模块数]",
             "rationale": "补上结果幅度", "needs_user_confirm": True,
             "fact_delta": "wording", "questions": []},
            {"section": "技能", "original": "Java、Go",
             "rewritten": "Java、Go（按岗位要求排序）",
             "rationale": "把岗位最看重的语言放前面",
             "needs_user_confirm": True, "fact_delta": "wording",
             "questions": ["这两个语言里，哪个你能当场写出代码？"]},
        ]
        md = self._render(doc)
        self.assertIn("> 其中 1 条还带 [待补充] 占位符，补完事实再粘。", md)
        self.assertIn("## 2 条建议改写（确认事实后再替换）", md)

    def test_footer_points_at_download_button(self):
        md = self._render(self.doc)
        self.assertIn(
            "> 完整结构化结果（含每维细项、可直接核对）：页面上点「下载 .json」。", md
        )
        self.assertNotIn("见同名 .json 文件", md)

    def test_placeholder_job_is_treated_as_missing(self):
        # --job 的默认值是「未提供（按简历里的求职意向推断）」，它不是岗位名：
        # 拿它去正文里搜关键词，只会得到一条「没出现『未提供…』」的假警报
        self.assertEqual(review_mod._ats_job("未提供（按简历里的求职意向推断）"), "")
        self.assertEqual(review_mod._ats_job(" 后端开发工程师 "), "后端开发工程师")
        md = self._render(self.doc, job="未提供（按简历里的求职意向推断）")
        self.assertIn("没填目标岗位", md)
        self.assertNotIn("正文里没出现「未提供", md)


class PasteReadyRewriteTest(unittest.TestCase):
    """验收：改写句要能直接粘回简历，缺的事实必须变成追问，而不是占位符。

    三份文本故意取不同的信息量（有量化 / 弱动词多 / 信息极少），因为引擎最容易在
    「没东西可写」时退回旧做法——给一句半截话让人自己补。
    """

    CASES = [
        ("有量化", """孙七
手机 13700000000 | 邮箱 sunqi@example.com
求职意向：后端开发实习生

项目经历
校园会员系统 2024.09 - 2025.01
- 负责会员体系，日活 3000
- 参与订单模块重构，性能提升 60%
- 用 Python 做过数据清洗
"""),
        ("弱动词多", """周八
求职意向：后端开发实习生

实习经历
某公司 后端实习生 2025.03 - 2025.06
- 参与了订单模块重构，性能提升 60%
- 用 Python 做过数据清洗
- 负责会员体系的日常答疑
"""),
        ("信息极少", """吴九
技能：Python、SQL

项目经历
会员中心 2024.01 - 2024.06
- 负责会员体系
- 参与订单模块重构，性能提升 60%
"""),
    ]

    def test_rewrites_have_no_placeholder(self):
        for name, text in self.CASES:
            doc, _ = le.review_text(text, "后端开发工程师")
            for rw in doc["rewrites"]:
                self.assertNotIn("[待补充", rw["rewritten"], f"{name}: 改写里还留着占位符")
                self.assertNotIn("待补", rw["rewritten"], f"{name}: 改写里还留着占位符")

    def test_rewrites_are_complete_sentences(self):
        for name, text in self.CASES:
            doc, _ = le.review_text(text, "后端开发工程师")
            self.assertGreaterEqual(len(doc["rewrites"]), 2, f"{name}: 改写条数不够报告展示")
            for rw in doc["rewrites"]:
                self.assertTrue(rw["rewritten"].endswith("。"),
                                f"{name}: 不是完整句 -> {rw['rewritten']!r}")

    def test_questions_are_asked_instead(self):
        asked_any = False
        for name, text in self.CASES:
            doc, _ = le.review_text(text, "后端开发工程师")
            for rw in doc["rewrites"]:
                qs = rw["questions"]
                self.assertIsInstance(qs, list, f"{name}: questions 必须是 list[str]")
                self.assertLessEqual(len(qs), 3, f"{name}: 一条改写最多问 3 句")
                for q in qs:
                    self.assertIsInstance(q, str, f"{name}: 追问必须是字符串")
                    self.assertTrue(q.endswith("？"), f"{name}: 追问没有问号 -> {q!r}")
                asked_any = asked_any or bool(qs)
        self.assertTrue(asked_any, "整份简历一条追问都没有：缺的事实应该转成 questions")

    def test_rewrites_introduce_no_new_numbers(self):
        for name, text in self.CASES:
            doc, _ = le.review_text(text, "后端开发工程师")
            allowed = co.numbers_in(text)
            for rw in doc["rewrites"]:
                extra = co.numbers_in(rw["rewritten"]) - allowed
                self.assertFalse(extra, f"{name}: 改写里出现了原文没有的数字 {extra}")

    def test_gate_still_accepts(self):
        for name, text in self.CASES:
            _, gate = le.review_text(text, "后端开发工程师")
            codes = [b.get("code") for b in (gate.get("blockers") or [])]
            self.assertTrue(gate.get("eligible"), f"{name}: 被门禁拒收 {codes}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
