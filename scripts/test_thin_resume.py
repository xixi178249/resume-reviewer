"""低信息简历（v2.4 D4）：字太少分成「垃圾 / 太短 / 建议模式 / 正常」四档，且不装能评分。

为什么单独一套：
    「太短」最容易被写成两种坏实现——
      1) 一律拒收：只写了学校和一段社团的学生被一句「至少 80 字」打回去，
         他不知道缺的是「结果」而不是「字数」；
      2) 假装能评：直接给 55 分，用户拿着这个分数去投递。
    这套测试钉住的是**第三种**：不评分，但说清缺哪几维的证据、先回答哪几个
    问题、按什么骨架补。所以「不许出现 score/verdict」「必须出现不评分及其理由」
    是硬断言，不是措辞偏好。

用法：
    python scripts/test_thin_resume.py
"""

from __future__ import annotations

import re
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "web"))

import rubric  # noqa: E402
import server  # noqa: E402
import thin_resume  # noqa: E402

# 一段真实会收到的「草稿」：学校 + 专业 + 一段社团，没有一个数字
DRAFT = (
    "姓名：李雷　电话：13800000000　邮箱：lilei@example.com\n"
    "教育背景：某某大学　市场营销　本科　2026 届\n"
    "校园经历：学生会宣传部干事，负责活动海报与公众号推文\n"
    "技能：Word、PPT\n"
)

# 140 个随机汉字：字数「够长」，但一条简历信号都没有（评测报告里点名的情形）
NOISE = "".join(chr(0x4e00 + (i * 37) % 2000) for i in range(140))

# 够正常评分的正文（120 字以上，含数字与经历）
FULL = (
    "求职意向：产品经理实习生\n"
    "教育背景：某某大学 信息管理与信息系统 本科 2026 届 GPA 3.6/4.0 专业前 10%\n"
    "实习经历：某科技公司 产品实习生 2025.07-2025.09\n"
    "负责订单模块需求梳理，输出 12 份需求文档；上线后订单创建成功率从 92% 提升到 99%。\n"
    "项目经历：校园二手交易平台，独立负责后端接口 8 个，日均订单 300 单，接口平均响应 120ms。\n"
    "技能：Axure、SQL、Python；证书：英语六级 560 分。\n"
)


# 凑长度用：像简历的杂字（同一个字重复过半会被判「垃圾」，那是另一档的判断）
_FILLER = "教育背景实习经历项目校园社团负责海报推文排版数据整理会议记录文档撰写"


def _pad(n: int) -> str:
    """返回长度恰好为 n 的假正文（字符多样，不会被 junk 规则命中）。"""
    return (_FILLER * (n // len(_FILLER) + 1))[:n]


class ThresholdTest(unittest.TestCase):
    """配置层：三个阈值必须能读、且相对关系成立。"""

    def test_reads_three_thresholds(self):
        cfg = rubric.thin()
        self.assertEqual(set(cfg), {"min_chars", "advisory_max", "max_questions"})
        for key, value in cfg.items():
            self.assertIsInstance(value, int, f"{key} 必须是整数")
            self.assertGreater(value, 0, f"{key} 必须大于 0")

    def test_min_below_advisory(self):
        # 反过来会导致「40 字走正常评分、120 字反而被拒」这种反直觉行为
        cfg = rubric.thin()
        self.assertLess(cfg["min_chars"], cfg["advisory_max"])

    def test_question_budget_is_sane(self):
        # 少于 3 个定位不准，超过 5 个用户不会答
        self.assertGreaterEqual(rubric.thin()["max_questions"], 3)
        self.assertLessEqual(rubric.thin()["max_questions"], 5)


class ClassifyTest(unittest.TestCase):
    """四档判定：边界必须与配置逐字一致。"""

    def test_empty_is_junk(self):
        self.assertEqual(thin_resume.classify(""), "junk")
        self.assertEqual(thin_resume.classify("   \n\t "), "junk")

    def test_placeholder_is_junk(self):
        for bad in ("test", "简历", "暂无", "1111111111", "aaaaaaaaaa", "。。。。。。"):
            self.assertEqual(thin_resume.classify(bad), "junk", bad)

    def test_keyboard_mash_is_junk(self):
        """键盘乱敲字数够长也必须拒收——不能让它走到结构校验再报「未通过」。"""
        cases = [
            "asdfghjkl" * 14,                      # 140 字无空格
            " ".join(["asdfghjkl"] * 14),          # 140 字带空格
            "ab" * 70,
            "abcdefghijklmnopqrstuvwxyz" * 2,      # 52 字母无空格
        ]
        for bad in cases:
            self.assertGreaterEqual(thin_resume.chars(bad), 40, bad[:20])
            self.assertEqual(thin_resume.classify(bad), "junk", bad[:20])

    def test_english_resume_is_not_junk(self):
        """真英文简历不能因为「没有中文」被判乱码。"""
        text = ("Education: University of Nottingham, BSc Computer Science, 2021-2024.\n"
                "Experience: Product intern at Acme, built SQL reports weekly.\n"
                "Skills: Python, SQL, Excel, Figma.")
        self.assertNotEqual(thin_resume.classify(text), "junk")

    def test_counts_without_whitespace(self):
        # 用像简历的杂字凑长度，再靠换行撑大——字数不该被空白灌水
        body = _pad(60)
        text = "\n".join([body[i:i + 4] for i in range(0, len(body), 4)])
        self.assertGreater(len(text), len(body))
        self.assertEqual(thin_resume.chars(text), len(body))
        self.assertEqual(thin_resume.classify(text), "advisory")

    def test_boundaries(self):
        cfg = rubric.thin()
        short = _pad(cfg["min_chars"] - 1)
        edge_low = _pad(cfg["min_chars"])
        edge_high = _pad(cfg["advisory_max"])
        over = _pad(cfg["advisory_max"] + 1)
        self.assertEqual(thin_resume.classify(short), "short")
        self.assertEqual(thin_resume.classify(edge_low), "advisory")
        self.assertEqual(thin_resume.classify(edge_high), "advisory")
        self.assertEqual(thin_resume.classify(over), "full")

    def test_real_draft_and_full(self):
        self.assertEqual(thin_resume.classify(DRAFT), "advisory")
        self.assertEqual(thin_resume.classify(FULL), "full")


class AdviseTest(unittest.TestCase):
    """建议模式的结构：不给分、缺口具体、问题有限且可回答。"""

    def setUp(self):
        self.adv = thin_resume.advise(DRAFT, "未提供（按简历里的求职意向推断）")

    def test_never_scores(self):
        for key in ("score", "overall_score", "verdict", "gates"):
            self.assertNotIn(key, self.adv, f"建议模式不许出现 {key}")
        self.assertFalse(self.adv["enough_for_score"])
        self.assertEqual(self.adv["mode"], "advisory")

    def test_missing_dimensions_are_real(self):
        dims = {m["dimension"] for m in self.adv["missing"]}
        # 全篇没有一个数字 → 结果与影响必须有缺口
        self.assertIn("impact", dims)
        # 没写求职意向 → 岗位对口要有缺口
        self.assertIn("role_fit", dims)
        for m in self.adv["missing"]:
            self.assertIn(m["dimension"], thin_resume.DIM_LABEL)
            self.assertEqual(m["label"], thin_resume.DIM_LABEL[m["dimension"]])
            self.assertGreater(len(m["why"]), 8, "只说「缺失」等于没说")

    def test_job_argument_fills_role_fit(self):
        adv = thin_resume.advise(DRAFT, "互联网 · 产品经理实习生")
        dims = {m["dimension"] for m in adv["missing"]}
        self.assertNotIn("role_fit", dims)
        self.assertTrue(adv["found"]["job"])

    def test_questions_bounded_and_answerable(self):
        qs = self.adv["questions"]
        self.assertTrue(qs)
        self.assertLessEqual(len(qs), rubric.thin()["max_questions"])
        self.assertEqual(len(qs), len(set(qs)), "问题不许重复")
        for q in qs:
            # 允许「问句 + 举例」，但必须真的在问（纯陈述句用户不会去补）
            self.assertIn("？", q, f"必须写成问句：{q}")
            self.assertGreaterEqual(len(q), 12, f"问题太短，答不出来：{q}")

    def test_fallback_question_when_nothing_missing(self):
        # 五类信号齐全但正文仍短：给一句兜底的「压成三行」，而不是空列表
        text = (
            "求职意向：产品经理；教育背景：某某大学 本科 2026 届 GPA 3.6；"
            "实习：某公司 负责需求 12 份 上线后 92% 提升到 99%；"
            "技能：Excel Python SQL；奖项：校级竞赛二等奖"
        )
        adv = thin_resume.advise(text)
        self.assertTrue(adv["questions"])


class MarkdownTest(unittest.TestCase):
    """报告层：必须写着「不评分」并给出理由，不许出现任何分数。"""

    def setUp(self):
        self.adv = thin_resume.advise(DRAFT)
        self.md = thin_resume.to_markdown(self.adv)

    def test_says_no_score_and_why(self):
        self.assertIn("暂不评分", self.md)
        self.assertIn("不评分", self.md)
        self.assertIn("至少两维没有证据", self.md)
        self.assertIn("比不给更糟", self.md)

    def test_has_questions_and_skeleton(self):
        self.assertIn("## 先回答这几个问题", self.md)
        self.assertIn("## 按这个骨架补", self.md)
        self.assertIn("基本信息", self.md)
        self.assertIn("结果：一个数字", self.md)

    def test_no_score_leaks(self):
        self.assertNotRegex(self.md, r"\d{2}\s*分\s*·")
        self.assertNotIn("综合评分", self.md)
        self.assertNotIn("overall_score", self.md)
        self.assertNotIn("/ 100", self.md)

    def test_warns_against_fabricating(self):
        self.assertIn("不要为了凑字数编数字", self.md)

    def test_chars_in_title(self):
        self.assertIn(f"当前 {self.adv['chars']} 字", self.md)


class ServerTest(unittest.TestCase):
    """整条路径：短草稿不进引擎、不为注定打不准的分要 key、不写报告目录。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old = (server.REPORTS, server.HISTORY, server.MOCK)
        server.REPORTS = Path(self.tmp.name)
        server.HISTORY = server.REPORTS / ".history.json"
        server.MOCK = False
        self.sid = "sess-" + uuid.uuid4().hex

    def tearDown(self):
        server.REPORTS, server.HISTORY, server.MOCK = self._old
        server.SESSIONS.pop(self.sid, None)
        self.tmp.cleanup()

    def _put(self, text):
        server.SESSIONS[self.sid] = {
            "name": "草稿.txt", "text": text, "images": [],
            "images_allowed": False, "notes": [], "content_sha256": "",
        }

    def review(self, **payload):
        payload.setdefault("session_id", self.sid)
        payload.setdefault("job", "")
        return server.api_review(payload)

    def test_draft_returns_advisory_not_score(self):
        self._put(DRAFT)
        r = self.review(mode="local")
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["mode"], "advisory")
        self.assertIsNone(r["score"], "建议模式不许给分")
        self.assertIsNone(r["verdict"], "没有分就没有「可投/待改」")
        self.assertEqual(r["review_id"], "", "没有分数就没有可下载的报告 id")
        self.assertEqual(r["engine"], "none", "不该声称用了某个引擎")
        self.assertIn("不评分", r["report"])
        self.assertEqual(r["advisory"]["mode"], "advisory")

    def test_draft_needs_no_key_even_in_llm_mode(self):
        # 用户点了「AI 深度评审」但正文只有草稿：先别要 key，因为这一次
        # 注定打不准，填了也是白花他的钱
        self._put(DRAFT)
        r = self.review(mode="llm")
        self.assertTrue(r["ok"], r.get("error"))
        self.assertEqual(r["mode"], "advisory")

    def test_nothing_written_to_reports(self):
        self._put(DRAFT)
        self.review(mode="local")
        written = [p.name for p in server.REPORTS.iterdir() if p.is_file()]
        self.assertEqual(written, [], f"建议模式不该落盘：{written}")

    def test_junk_rejected_with_retryable_code(self):
        self._put("test")
        r = self.review(mode="local")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "RESUME_TOO_THIN")
        self.assertTrue(r["retryable"])
        # junk 与 short 的原因不同，文案不能混：126 字的乱码说「低于 40 字」会自相矛盾
        self.assertIn("读不出", r["error"], "乱码要说清是「读不出简历内容」")
        self.assertNotIn("低于", r["error"], "乱码不能说成「低于 40 字」")

    def test_short_text_says_below_min(self):
        self._put("张三 本科 计算机 想找实习")
        r = self.review(mode="local")
        self.assertEqual(r["code"], "RESUME_TOO_THIN")
        self.assertIn(str(rubric.thin()["min_chars"]), r["error"], "写得太少要说清门槛")
        self.assertNotIn("读不出", r["error"], "正常短文不能被说成乱码")

    def test_full_resume_still_scores(self):
        self._put(FULL)
        r = self.review(mode="local")
        self.assertTrue(r["ok"], r.get("error"))
        self.assertNotEqual(r.get("mode"), "advisory")
        self.assertIsInstance(r["score"], int)


class NoSignalTest(unittest.TestCase):
    """够长但不是简历：不许硬评到「结构校验失败」，要说清缺什么。"""

    def test_random_cjk_has_no_signal(self):
        self.assertTrue(thin_resume.no_resume_signal(NOISE))

    def test_real_resume_has_signal(self):
        self.assertFalse(thin_resume.no_resume_signal(FULL))
        self.assertFalse(thin_resume.no_resume_signal(DRAFT))

    def test_english_text_is_not_judged_as_noise(self):
        # 中文信号表在英文正文上必然全灭；不能因此把英文简历判成乱码
        en = ("John Smith. Software Engineer with five years at Google. "
              "Built data systems, led teams, shipped products. ") * 3
        self.assertFalse(thin_resume.no_resume_signal(en))
        self.assertLess(thin_resume.cjk_ratio(en), 0.4)


class RepeatedResumeTest(unittest.TestCase):
    """把同一份简历贴两遍、三遍，不许被判成键盘乱码（v2.7.6 线上回归）。"""

    def test_pasted_twice_is_not_junk(self):
        self.assertFalse(thin_resume.looks_like_junk(FULL + FULL))

    def test_pasted_three_times_is_not_junk(self):
        self.assertFalse(thin_resume.looks_like_junk(FULL + FULL + FULL))
        self.assertEqual(thin_resume.classify(FULL * 3), "full")

    def test_mash_with_digits_is_still_junk(self):
        # 有数字不能成为免判理由
        self.assertTrue(thin_resume.looks_like_junk("asdf1234" * 20))


class NoSignalServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_reports = server.REPORTS
        server.REPORTS = Path(self.tmp.name)
        server.SESSIONS.clear()

    def tearDown(self):
        server.REPORTS = self._old_reports
        server.SESSIONS.clear()
        self.tmp.cleanup()

    def _put(self, text):
        sid = uuid.uuid4().hex
        server.SESSIONS[sid] = {"text": text, "name": "n.txt", "kind": "pasted-text"}
        return sid

    def test_long_garbage_gets_thin_error_not_validation_failure(self):
        sid = self._put(NOISE)
        r = server._api_review_impl({"session_id": sid, "job": "", "mode": "local"})
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "RESUME_TOO_THIN")
        self.assertTrue(r["retryable"])
        self.assertIn("没找到", r["error"])
        self.assertNotIn("结构校验", r["error"], "不该让用户看到最后一道校验的报错")

    def test_long_garbage_writes_nothing(self):
        sid = self._put(NOISE)
        server._api_review_impl({"session_id": sid, "job": "", "mode": "local"})
        self.assertEqual([p.name for p in server.REPORTS.iterdir()], [])


class NoIssueButOkTest(unittest.TestCase):
    """规则引擎一条问题都没找到时，不许拿「未通过事实与结构校验」打发用户。

    门禁的 `issues ≥ 1` 是**模型契约**（怕模型偷懒不给问题）。规则引擎不给 issues
    是因为它真没找到可回指的问题——一份每条要点都带数字、结构也齐的简历就是这样。
    v2.7.6 线上就撞上了：好简历拿到「这次结果未通过事实与结构校验，请重试一次」。
    """

    CLEAN = (
        "求职意向：产品运营实习生\n"
        "教育背景\n2022.09-2026.06 某某大学 市场营销 本科\n"
        "实习经历\n2025.07-2025.10 某某科技有限公司 产品运营实习生\n"
        "- 负责会员体系日常运营，搭建用户分层与召回机制，季度活跃用户从 3.1 万提升到 4.8 万（+55%）\n"
        "- 设计 A/B 实验 12 组，付费转化率从 2.1% 提升到 3.4%，年化增收 86 万元\n"
        "- 输出周报 40 份，推动 6 个需求上线，其中 3 个进入季度重点\n"
        "专业技能\n- SQL/Python 数据分析、Tableau、A/B 实验设计、用户增长\n"
        "校园经历\n2023.09-2024.06 学生会 外联部部长，拉取赞助 12 万元\n"
    )

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old = (server.REPORTS, server.HISTORY, server.MOCK)
        server.REPORTS = Path(self.tmp.name)
        server.HISTORY = server.REPORTS / ".history.json"
        server.MOCK = False
        self.sid = "sess-" + uuid.uuid4().hex
        server.SESSIONS[self.sid] = {
            "name": "干净简历.txt", "text": self.CLEAN, "images": [],
            "images_allowed": False, "notes": [], "content_sha256": "",
        }

    def tearDown(self):
        server.REPORTS, server.HISTORY, server.MOCK = self._old
        server.SESSIONS.pop(self.sid, None)
        self.tmp.cleanup()

    def test_clean_resume_gets_a_report_not_a_refusal(self):
        r = server._api_review_impl({"session_id": self.sid, "job": "产品运营实习生",
                                     "industry": "tech", "mode": "local"})
        self.assertTrue(r.get("ok"), r.get("error"))
        self.assertIsInstance(r["score"], int)
        self.assertTrue(r["report"].strip(), "报告不能是空的")
        self.assertNotIn("结构校验", r.get("error") or "")

    def test_missing_sections_issue_stays_actionable(self):
        """「缺章节」那条问题必须带得回原文的建议，否则会被门禁撤下，最后一条不剩。"""
        import local_engine
        import quality_gate
        doc = local_engine.build(self.CLEAN, "产品运营实习生", "", industry="tech")
        gate = quality_gate.evaluate(doc, self.CLEAN)
        self.assertTrue(gate["eligible"], gate.get("blockers"))
        self.assertGreaterEqual(len(gate["doc"].get("issues") or []), 1,
                                "干净简历也该留下「缺项目/获奖章节」这条可执行的问题")


class ExtractEarlyTest(unittest.TestCase):
    """导入这一步就该挡住乱码：等到评审才说「读不出简历」已经太晚。

    实测（2026-12-09 深度自测）：`POST /api/extract {"text": "asdfghjkl " * 30}`
    返回 ok:true、拿到 session，用户以为导入成功，点评审才被拒——中间那一步
    白等一次，还以为是自己文件的问题。
    """

    def setUp(self):
        self._old = server.SESSIONS
        server.SESSIONS = {}

    def tearDown(self):
        server.SESSIONS = self._old

    def test_mash_is_rejected_at_extract(self):
        text = "asdfghjkl " * 30                    # 300 字，长度早就够
        r = server.api_extract({"name": "简历.txt", "text": text})
        self.assertFalse(r.get("ok"), r)
        self.assertEqual(r.get("code"), "TEXT_UNREADABLE")
        self.assertIn("没有简历内容", r.get("error", ""))
        self.assertEqual(server.SESSIONS, {}, "挡下了就不该留 session")

    def test_html_only_is_rejected_at_extract(self):
        text = "<div><span></span></div>" * 8
        r = server.api_extract({"name": "页面.html", "text": text})
        self.assertFalse(r.get("ok"), r)
        self.assertEqual(r.get("code"), "TEXT_UNREADABLE")

    def test_real_resume_still_passes(self):
        r = server.api_extract({"name": "简历.txt", "text": NoIssueButOkTest.CLEAN})
        self.assertTrue(r.get("ok"), r.get("error"))
        self.assertEqual(len(server.SESSIONS), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
