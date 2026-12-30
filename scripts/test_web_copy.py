"""页面文案与门槛的「不许自相矛盾」测试。

为什么单独一个套件：用户读到的每一个数字，都可能来自三个地方——
`config/rubric.yaml`（真值）、`web/index.html`（页面写的）、`docs/评分规则.md`（公开文档）。
外部评测报告就是被这几处不一致绊住的（页面说 80 字、规则页写 40；
首屏承诺 15~45 秒，实际默认走的是 1~5 秒的基础评测）。
这个套件把「三处必须一致」变成断言，改错就红。
"""
from __future__ import annotations

import json
import os
import re
import sys
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "web"))

import rubric  # noqa: E402
import info_pages  # noqa: E402
import rules_page  # noqa: E402
import server  # noqa: E402
import thin_resume  # noqa: E402

INDEX = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
CHAT = (ROOT / "web" / "chat.html").read_text(encoding="utf-8")
SERVER_SRC = (ROOT / "web" / "server.py").read_text(encoding="utf-8")
APP_VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").lstrip("\ufeff").strip()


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


class ThinReasonCopyTest(unittest.TestCase):
    """「太短」与「乱码」是两种原因，共用一个模板就会自相矛盾。

    外部评测抓到的是：正文 126 个字被判 junk，页面却写「正文只有 126 字，
    低于 40 字」——同一个句子里 126 > 40，用户直接不信这个产品。
    """

    JUNK_CANDIDATES = ("asdfghjkl" * 14, "qwertyuiop" * 14, "1" * 140)

    def _review(self, text: str) -> dict:
        sid = "sess-" + uuid.uuid4().hex
        server.SESSIONS[sid] = {"text": text, "name": "n.txt", "kind": "pasted-text"}
        return server._api_review_impl({"session_id": sid, "job": "", "mode": "local"})

    def _junk_text(self) -> str:
        for text in self.JUNK_CANDIDATES:
            if thin_resume.classify(text) == "junk":
                return text
        self.fail("thin_resume 的 junk 档失效了：140 个乱敲字符没一个被判成乱码")

    def test_junk_never_says_below_min_chars(self):
        text = self._junk_text()
        r = self._review(text)
        err = r.get("error") or ""
        n = thin_resume.chars(text)
        self.assertEqual(r.get("code"), "RESUME_TOO_THIN")
        self.assertIn("读不出任何简历内容", err, "乱码要直接说「读不出简历内容」")
        self.assertIn(f"有 {n} 字", err, "字数要如实写出，别让用户自己数")
        self.assertNotIn("低于", err, f"{n} 字却报「低于 … 字」，数字自相矛盾")

    def test_short_keeps_threshold_from_config(self):
        cfg = rubric.thin()
        text = "你好"
        r = self._review(text)
        err = r.get("error") or ""
        self.assertEqual(r.get("code"), "RESUME_TOO_THIN")
        self.assertIn(f"正文只有 {thin_resume.chars(text)} 字", err)
        self.assertIn(f"低于 {cfg['min_chars']} 字", err, "门槛必须来自 rubric，不能写死")
        self.assertNotIn("读不出", err, "真·短正文不该被说成乱码")

    def test_the_two_reasons_are_not_the_same_sentence(self):
        junk = self._review(self._junk_text()).get("error") or ""
        short = self._review("你好").get("error") or ""
        self.assertNotEqual(junk, short, "两种原因共用一句话，就会再出现 126 字低于 40 字")


class InfoPagesTest(unittest.TestCase):
    """隐私页 / 更新日志页（评测 13/14/A）：页面必须真的能打开，且说人话。"""

    def test_privacy_says_what_is_kept_and_what_is_not(self):
        page = info_pages.render_privacy()
        for must in ("隐私与数据", "reports/", "重启即清空", "不代用",
                     "不用你的 Key 就不发模型", "不留历史", "GitHub Issues"):
            self.assertIn(must, page, f"隐私页少了「{must}」")
        # 脱敏口径必须和 extract_text/ingest 的实际行为对得上（邮箱保留域名）
        self.assertIn("保留域名", page)
        self.assertIn("姓名、学校、公司、项目不脱敏", page)

    def test_privacy_and_changelog_are_in_the_footer_chain(self):
        for page in (info_pages.render_privacy(), info_pages.render_changelog()):
            self.assertIn('href="/privacy"', page)
            self.assertIn('href="/changelog"', page)
            self.assertIn('href="/rules"', page)
            self.assertIn("应用 v", page)
            self.assertIn("量表 v", page)

    def test_changelog_lists_current_and_previous_versions(self):
        page = info_pages.render_changelog()
        self.assertIn(f"v{APP_VERSION}", page, "更新日志必须包含当前版本（读 VERSION，不写死）")
        self.assertIn("v2.7.2", page, "至少要有上一版可回看")
        self.assertGreaterEqual(page.count('class="entry"'), 3, "要求列三版")
        self.assertGreaterEqual(page.count("<li>"), 9, "每版 3~6 条 bullet，三版合计至少 9 条")

    def test_changelog_survives_missing_docs(self):
        # 发布包会裁掉 docs/（.dockerignore 就干这个），页面不能因此 500
        real = info_pages.DOCS
        info_pages.DOCS = Path("/nonexistent-docs-for-test")
        try:
            page = info_pages.render_changelog()
        finally:
            info_pages.DOCS = real
        self.assertIn("更新日志", page)
        self.assertIn("v2.7.2", page, "读不到 docs 时要走内置兜底")


class VersionLabelTest(unittest.TestCase):
    """全站只有一种版本写法：「应用 vX · 量表 vY」，两个号都来自文件。"""

    def test_label_reads_version_file_and_rubric(self):
        label = info_pages.version_label()
        self.assertEqual(label, f"应用 v{APP_VERSION} · 量表 {rubric.get('prompt_version')}")
        self.assertNotIn("vv", label, "前缀 v 只能有一个")

    def test_label_tolerates_v_prefix(self):
        self.assertEqual(info_pages.version_label("2.7.4", "1.8"), "应用 v2.7.4 · 量表 v1.8")
        self.assertEqual(info_pages.version_label("v2.7.4", "v1.8"), "应用 v2.7.4 · 量表 v1.8")

    def test_index_and_chat_have_no_hardcoded_version(self):
        for name, text in (("index.html", INDEX), ("chat.html", CHAT)):
            self.assertIn("__VERSION_LABEL__", text, f"{name} 的版本号要由服务端注入")
        # 只盯「会被当成产品版本读出来」的写法；代码注释里提历史版本不算
        for stale in ("在线版 v", "v2.7.3", "v2.7.4", "v2.1.0"):
            self.assertNotIn(stale, INDEX, f"index.html 里还有写死的版本号「{stale}」")
        self.assertNotIn("v2.1.0", CHAT, "chat.html 页头的版本号写死过，改成服务端注入")

    def test_server_injects_label_into_both_pages(self):
        for must in ('_page_html("index.html")', '_page_html("chat.html")',
                     "def _page_html", "__VERSION_LABEL__"):
            self.assertIn(must, SERVER_SRC)


class InfoRoutesTest(unittest.TestCase):
    """13/14/A 的落地检查：路由存在，页脚/侧栏有入口。"""

    def test_server_serves_privacy_and_changelog(self):
        self.assertIn('route == "/privacy"', SERVER_SRC)
        self.assertIn('route == "/changelog"', SERVER_SRC)

    def test_index_footer_links(self):
        for must in ('href="/privacy"', 'href="/changelog"', 'href="/rules"',
                     "github.com/xixi178249/resume-reviewer/issues",
                     'id="footVer"'):
            self.assertIn(must, INDEX, f"侧栏页脚少了 {must}")
        self.assertIn("/chat?from=review", INDEX, "「在线改简历」入口要带着报告跳转")

    def test_chat_footer_links(self):
        for must in ('class="chat-foot"', 'href="/privacy"', 'href="/changelog"',
                     'href="/rules"', 'id="footVer"',
                     "github.com/xixi178249/resume-reviewer/issues"):
            self.assertIn(must, CHAT, f"改简历页页脚少了 {must}")

    def test_rules_footer_has_feedback_link(self):
        rules_page.reset_cache()
        page = rules_page.render()
        self.assertIn("github.com/xixi178249/resume-reviewer/issues", page,
                      "规则页页脚也要能直接去提反馈")


class DurationCopyTest(unittest.TestCase):
    """6：耗时文案必须跟着「评测方式」走，基础模式一律 1~5 秒。"""

    def test_local_mode_option_has_no_llm_duration(self):
        self.assertNotIn("1 次 · 约 15~45 秒", INDEX, "基础模式默认选项不能再写 15~45 秒")
        self.assertIn('data-local="1 次 · 通常 1~5 秒"', INDEX)
        self.assertIn('data-llm="1 次 · 通常 15~45 秒"', INDEX,
                      "深评的耗时文案要单独存一份，切模式时换，不是删掉")

    def test_option_text_is_synced_on_mode_switch(self):
        self.assertIn("function syncModeCopy", INDEX)
        self.assertIn("syncModeCopy();", INDEX, "setMode 里要真的调用它")
        self.assertIn("function reviewEta", INDEX, "耗时文案只能有这一个出处")

    def test_first_screen_does_not_promise_llm_duration(self):
        # 首屏工作区副标题在基础模式下只能说 1~5 秒
        self.assertIn("上传一份简历：基础评测通常 1~5 秒", INDEX)
        self.assertIn("function workSubForStep1", INDEX)


class PasteThresholdCopyTest(unittest.TestCase):
    """7：粘贴框要写全 40 / 120 两档，不能只说「不到 120 给建议」。"""

    def test_placeholder_states_all_three_tiers(self):
        m = re.search(r'id="paste"[^>]*placeholder="([^"]*)"', INDEX, re.S)
        self.assertIsNotNone(m, "找不到粘贴框的 placeholder")
        text = m.group(1)
        for must in ("40", "120", "不打分"):
            self.assertIn(must, text, f"粘贴框门槛少了「{must}」")

    def test_thin_hint_uses_config_values(self):
        self.assertIn("function thinHint", INDEX)
        self.assertIn("THIN.min_chars", INDEX)
        self.assertIn("THIN.advisory_max", INDEX)


class SidebarLayoutTest(unittest.TestCase):
    """C：1455×901 下侧栏页脚不许重叠、不许被视口底部裁掉。

    静态断言钉住的是「为什么之前会裁」：顶栏在第一行，侧栏却自己撑 100dvh，
    多出来的那一截正好是顶栏高度。真正的几何验收用 headless 截图做过。
    """

    def test_side_height_comes_from_grid_row(self):
        m = re.search(r"\.side\{[^}]*\}", INDEX)
        self.assertIsNotNone(m)
        self.assertNotIn("height:100dvh", m.group(0),
                         "侧栏再写 100dvh 会连顶栏一起算，页脚被顶出视口")
        self.assertIn("min-height:0", m.group(0))

    def test_app_clips_and_scrolls_inner_regions(self):
        m = re.search(r"\.app\{[^}]*\}", INDEX)
        self.assertIn("grid-template-rows:auto minmax(0,1fr)", INDEX)
        self.assertIn("overflow:hidden", m.group(0))
        self.assertIn(".hist{flex:1;min-height:0", INDEX, "历史区要能滚动才让得出页脚空间")
        self.assertIn(".side-foot{flex:0 0 auto", INDEX, "页脚绝不能被压缩")
        self.assertIn(".preview-col{", INDEX)
        self.assertIn("min-height:0", re.search(r"\.preview-col\{[^}]*\}", INDEX).group(0))


class RulesPageCssTest(unittest.TestCase):
    """/rules 的样式曾经整块失效：SHELL 用 str.replace 注入，却把 CSS 写成了 {{ }}。"""

    def tearDown(self):
        rules_page.reset_cache()

    def test_css_is_not_double_braced(self):
        rules_page.reset_cache()
        page = rules_page.render()
        self.assertNotIn("{{", page, "双花括号会原样输出到浏览器，CSS 变量全线失效")
        # 只校验「:root 后紧跟单层花括号的变量定义」，变量名会随主题改，别钉死具体变量
        self.assertRegex(page, r":root\{--[a-z]")
        self.assertNotIn("__VERSION_LABEL__", page)
        self.assertIn("应用 v", page)

    def test_rules_page_links_information_pages(self):
        rules_page.reset_cache()
        page = rules_page.render()
        self.assertIn('href="/privacy"', page)
        self.assertIn('href="/changelog"', page)


class DesensitizeTest(unittest.TestCase):
    """手机号/邮箱的打码口径。

    之前手机号规则会把 `13812345678@163.com` 的本地部分切成
    `[手机号已脱敏]@163.com`，邮箱就认不出来了；而整串邮箱遮成
    `[邮箱已脱敏]` 又让用户核对不上自己贴的是哪个邮箱。所以：
    先邮箱（只遮中间、留域名）后手机号，两个抽取入口口径必须一致。
    """

    @staticmethod
    def _mods():
        import extract_text
        import ingest
        return extract_text, ingest

    def test_phone_still_fully_masked(self):
        extract_text, ingest = self._mods()
        for mod in (extract_text, ingest):
            out = mod.desensitize("电话 13812345678 可联系")
            self.assertIn("[手机号已脱敏]", out)
            self.assertNotIn("13812345678", out)

    def test_email_whose_local_part_is_a_phone_number(self):
        extract_text, ingest = self._mods()
        for mod in (extract_text, ingest):
            out = mod.desensitize("13812345678@163.com")
            self.assertEqual(out, "1***8@163.com")
            self.assertIn("@163.com", out, "域名要留着，否则用户认不出是哪个邮箱")

    def test_email_keeps_first_and_last_char(self):
        extract_text, ingest = self._mods()
        for mod in (extract_text, ingest):
            self.assertEqual(mod.desensitize("zhangsan@example.com"), "z***n@example.com")

    def test_short_email_local_part_keeps_first_char_only(self):
        extract_text, ingest = self._mods()
        for mod in (extract_text, ingest):
            self.assertEqual(mod.desensitize("ab@x.com"), "a***@x.com")

    def test_no_bare_phone_number_survives(self):
        extract_text, ingest = self._mods()
        text = "手机 13812345678 邮箱 13812345678@163.com 身份证 110101199001011234"
        for mod in (extract_text, ingest):
            out = mod.desensitize(text)
            self.assertIsNone(re.search(r"(?<!\d)1[3-9]\d{9}(?!\d)", out),
                              f"{mod.__name__} 打码后仍残留完整手机号")

    def test_both_entrypoints_share_one_policy(self):
        extract_text, ingest = self._mods()
        text = "手机 13812345678 邮箱 lilei@example.com 身份证 110101199001011234"
        self.assertEqual(extract_text.desensitize(text), ingest.desensitize(text),
                         "extract_text 与 ingest 的脱敏口径必须一致，否则同一份简历换个入口打码规则就变了")


class FormatBadgeConsistencyTest(unittest.TestCase):
    """分数卡与报告顶部的格式徽章必须说同一句话。

    v2.7.4 之前分数卡直接读 `format_review.verdict`（原始 risky），报告顶部却用
    `review._format_badge()`（知道「没看过页面图」这一档），于是同一屏出现
    「报告：格式未评」+「分数卡：格式有风险」。外部评测把这类自相矛盾列为 P0。
    """

    def test_page_prefers_server_label(self):
        self.assertIn("format_label", INDEX, "页面必须优先用服务端给的 format_label")
        self.assertIn("format_known", INDEX, "页面要用 format_known 决定警告色还是中性色")

    def test_page_no_longer_maps_verdict_directly(self):
        # 只允许在 formatLabel() 的兜底分支里出现旧的映射
        self.assertEqual(INDEX.count("FORMAT[extra.format]"), 1,
                         "原始 verdict 的映射只许留一处兜底，别又在别处读 extra.format 拼文案")

    def test_server_ships_label_and_known(self):
        self.assertGreaterEqual(SERVER_SRC.count('"format_label"'), 2,
                                "两个响应构造点（本次评审 / 历史报告）都要带 format_label")
        self.assertGreaterEqual(SERVER_SRC.count('"format_known"'), 2)
        self.assertIn("review_mod._format_badge", SERVER_SRC,
                      "徽章文案要复用报告层那一个函数，不许前端另写一套规则")

    def test_local_result_is_unrated(self):
        """规则引擎不带页面图时，服务端给的 label 必须是「未评」而不是「有风险」。"""
        import review as review_mod
        doc = {"format_review": {"verdict": "risky",
                                 "visual_level": {"known": False, "checks": []}}}
        self.assertEqual(review_mod._format_badge(doc["format_review"]), "格式未评（需要页面图）")
        self.assertFalse(server._format_known(doc))


class ChangelogSplitTest(unittest.TestCase):
    """A：v2.7.5 / v2.7.6 / v2.7.7 必须各自成一份文件，页面才读得到。

    之前这三版是「再补一个」追加在 `CHANGELOG-v2.7.4.md` 里的，而页面按
    **文件名里的版本号**排序取最近几版，于是新发的三版一条都看不到——
    外部评测点名的就是这条。
    """

    VERSIONS = ("2.7.4", "2.7.5", "2.7.6", "2.7.7")

    def _text(self, ver: str) -> str:
        path = ROOT / "docs" / f"CHANGELOG-v{ver}.md"
        self.assertTrue(path.exists(), f"缺 docs/CHANGELOG-v{ver}.md")
        return path.read_text(encoding="utf-8")

    def test_each_version_has_its_own_file(self):
        for ver in self.VERSIONS:
            self.assertGreater(len(self._text(ver).strip()), 200,
                               f"v{ver} 的 changelog 太短，像是搬漏了")

    def test_one_level1_heading_naming_its_own_version(self):
        # 防「搬错文件」：一级标题里的版本号必须与文件名完全一致，且只有这一版
        for ver in self.VERSIONS:
            heads = [ln for ln in self._text(ver).splitlines() if ln.startswith("# ")]
            self.assertEqual(len(heads), 1, f"v{ver} 只该有一个一级标题，实际 {heads!r}")
            self.assertEqual(re.findall(r"v(\d+(?:\.\d+)+)", heads[0]), [ver],
                             f"v{ver} 的标题写成了 {heads[0]!r}，与文件名不一致")

    def test_moved_sections_are_not_left_behind(self):
        src = (ROOT / "docs" / "CHANGELOG-v2.7.4.md").read_text(encoding="utf-8")
        for stale in ("# 补一个 v2.7.5", "再补一个 v2.7.6", "再补 v2.7.7"):
            self.assertNotIn(stale, src, f"v2.7.4 里还留着「{stale}」，同一版就写了两处")
        for ver in ("2.7.5", "2.7.6", "2.7.7"):
            self.assertNotIn(f"# v{ver}", src, f"v{ver} 的正文不该再留在 v2.7.4 的文件里")


class ChangelogPageVersionsTest(unittest.TestCase):
    """D：页面真把 v2.7.5 / v2.7.6 / v2.7.7 列出来了，而且不是「只有标题」。"""

    def test_recent_versions_are_all_listed(self):
        page = info_pages.render_changelog()
        versions = re.findall(r'class="ver">([^<]+)<', page)
        for ver in ("v2.7.5", "v2.7.6", "v2.7.7", "v2.7.4"):
            self.assertIn(ver, versions, f"更新日志里看不到 {ver}")
        self.assertEqual(versions, sorted(versions, key=info_pages._version_tuple, reverse=True),
                         "最新的版本要排在最上面，别按文件名原序")

    def test_lead_line_matches_what_is_rendered(self):
        page = info_pages.render_changelog()
        self.assertIn(f"最多列 {info_pages.CHANGELOG_LIMIT} 版", page,
                      "页头写的版数要与 _load_versions 的 limit 同源，别再写死数字")
        self.assertNotIn("只列最近三版", page, "现在列的不止三版，文案不许还说三版")
        self.assertEqual(page.count('class="entry"'), info_pages.CHANGELOG_LIMIT)

    def test_no_entry_is_title_only(self):
        # 三版新 changelog 只有 `##` 大节、没有 `###` 条目，页面不能只剩一行标题
        page = info_pages.render_changelog()
        for section in page.split('<section class="entry">')[1:]:
            section = section.split("</section>")[0]
            self.assertTrue("<ul>" in section or 'class="sum"' in section,
                            f"条目只有标题、下面空着：{section[:80]}")


class FeedbackEmailTest(unittest.TestCase):
    """B：反馈邮箱只能来自环境变量 `CONTACT_EMAIL`，且必须是完整地址。

    仓库里不许出现真实邮箱（要公开），所以没配置时页面上什么邮箱都不能有；
    配置了就必须能点到；配了一个残地址则当没配——半截地址点不动，比没有更糟。
    """

    LEGAL = "feedback@example.com"

    def setUp(self):
        self._saved = os.environ.pop(info_pages.EMAIL_ENV, None)

    def tearDown(self):
        os.environ.pop(info_pages.EMAIL_ENV, None)
        if self._saved is not None:
            os.environ[info_pages.EMAIL_ENV] = self._saved

    def _pages(self) -> tuple[str, ...]:
        return (info_pages.render_privacy(), info_pages.render_changelog(),
                info_pages.render_not_found("/nope"))

    def test_unset_means_no_mailto_and_no_placeholder(self):
        self.assertEqual(info_pages.feedback_email(), "")
        for page in self._pages():
            self.assertNotIn("mailto:", page, "没配邮箱时不许渲染 mailto")
            self.assertNotIn("反馈邮箱", page, "没配邮箱时也不许留一个空着的「反馈邮箱：」")

    def test_legal_address_shows_up_on_every_page(self):
        os.environ[info_pages.EMAIL_ENV] = f"  {self.LEGAL}  "
        self.assertEqual(info_pages.feedback_email(), self.LEGAL, "两端空白要先 strip 掉")
        for page in self._pages():
            self.assertIn(f"mailto:{self.LEGAL}", page, "配了邮箱，页脚与 404 都要给 mailto")
            self.assertIn(f"邮箱反馈（{self.LEGAL}）", page, "链接文案要写出地址本身")

    def test_illegal_values_are_treated_as_absent(self):
        for bad in ("abc", "a@b", "a@@b.com", "a@b.", "a b@c.com", ""):
            os.environ[info_pages.EMAIL_ENV] = bad
            self.assertEqual(info_pages.feedback_email(), "",
                             f"{bad!r} 不是完整邮箱（一个 @、两边非空、域名带点），不该被采用")
            self.assertNotIn("mailto:", info_pages.render_not_found(), f"{bad!r} 漏成了 mailto")

    def test_footer_and_404_share_one_fragment(self):
        os.environ[info_pages.EMAIL_ENV] = self.LEGAL
        frag = info_pages.feedback_links()
        self.assertIn(f"mailto:{self.LEGAL}", frag)
        for page in self._pages():
            self.assertIn(frag, page, "页脚与 404 要复用同一段片段，别各写一套「有没有邮箱」")


class NotFoundPageTest(unittest.TestCase):
    """C：404 页要像个页面——说清没这个页面、给两条路、给反馈入口。"""

    def setUp(self):
        self._saved = os.environ.pop(info_pages.EMAIL_ENV, None)

    def tearDown(self):
        os.environ.pop(info_pages.EMAIL_ENV, None)
        if self._saved is not None:
            os.environ[info_pages.EMAIL_ENV] = self._saved

    def test_is_a_complete_page_with_two_ways_back(self):
        page = info_pages.render_not_found()
        self.assertTrue(page.lstrip().startswith("<!DOCTYPE html>"), "404 必须是整页，不是一行 JSON")
        self.assertIn("404", page)
        self.assertIn("这个地址没有页面", page)
        self.assertIn('class="top"', page, "404 页也要有站内导航")
        self.assertIn('href="/"', page)
        self.assertIn("回首页", page)
        self.assertIn('href="/chat"', page)
        self.assertIn("去改稿工作台", page)
        self.assertIn("github.com/xixi178249/resume-reviewer/issues", page,
                      "404 页也得能直接提反馈")

    def test_requested_path_is_escaped(self):
        page = info_pages.render_not_found("/foo?x=1&y=<script>alert(1)</script>")
        self.assertIn("你访问的是", page)
        self.assertIn("/foo?x=1&amp;y=&lt;script&gt;", page, "地址栏来的字符串必须转义")
        self.assertNotIn("<script>", page, "地址里的标签不许原样进页面")

    def test_empty_label_leaves_no_blank_row(self):
        page = info_pages.render_not_found()
        self.assertNotIn("你访问的是", page)
        self.assertNotIn("<code></code>", page, "没传路径就别留一个空的行内代码")

    def test_copy_is_written_for_candidates(self):
        page = info_pages.render_not_found("/nope")
        for jargon in ("后端", "服务端"):
            self.assertNotIn(jargon, page, f"404 页是给投简历的人看的，不该出现「{jargon}」")
        self.assertIn("写错", page)
        self.assertIn("旧链接", page)


class ChangelogShipsInImageTest(unittest.TestCase):
    """线上 /changelog 停在 v2.7.4 的根因是镜像里没有 docs/。

    页面加载器按**文件名**取版本号，文件不在镜像里就只剩写死的 _FALLBACK，
    于是每发一版都得手工改代码 —— 外部评测连着两次撞上同一个「更新日志滞后」。
    这里钉两件事：镜像必须带上 CHANGELOG 文件；_FALLBACK 不能和 docs/ 漂开。
    """

    ROOT = Path(__file__).resolve().parent.parent

    def test_dockerignore_keeps_changelog_files(self):
        text = (self.ROOT / ".dockerignore").read_text(encoding="utf-8")
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        # Docker 取最后一条匹配：否定规则必须排在 `docs/` 与 `*.md` 之后
        last_docs = max(i for i, ln in enumerate(lines) if ln == "docs/")
        last_glob = max(i for i, ln in enumerate(lines) if ln == "*.md")
        for rule in ("!docs/", "!docs/CHANGELOG-*.md"):
            self.assertIn(rule, lines, f".dockerignore 少了 {rule}，镜像里就没有更新日志，线上只能读 _FALLBACK")
            self.assertGreater(lines.index(rule), last_docs, f"{rule} 必须写在 docs/ 之后（Docker 取最后一条匹配）")
            self.assertGreater(lines.index(rule), last_glob, f"{rule} 必须写在 *.md 之后")

    def test_dockerfile_copies_docs(self):
        """Dockerfile 是逐个目录 COPY 的，.dockerignore 放行不等于进镜像。"""
        text = (self.ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^\s*COPY\s+docs\s+\./docs\s*$",
                         "Dockerfile 没有 COPY docs —— /changelog 与 /rules 会退化成写死的兜底")

    def test_every_fallback_version_has_a_real_file(self):
        for ver in info_pages._FALLBACK:
            path = self.ROOT / "docs" / f"CHANGELOG-{ver}.md"
            self.assertTrue(path.exists(), f"_FALLBACK 里有 {ver}，但 docs/CHANGELOG-{ver}.md 不存在（会漂开）")

    def test_current_version_is_listed_after_release(self):
        """发新版必须能被页面列出来：当前版本要么有 CHANGELOG 文件，要么在 _FALLBACK 里。"""
        current = (self.ROOT / "VERSION").read_text(encoding="utf-8").strip()
        files = {re.search(r"v(\d+(?:\.\d+)+)", p.name).group(1)
                 for p in (self.ROOT / "docs").glob("CHANGELOG-v*.md")}
        fallback = {v.lstrip("v") for v in info_pages._FALLBACK}
        self.assertIn(current, files | fallback,
                      f"VERSION 是 {current}，但 /changelog 上找不到它：发版时忘了写 docs/CHANGELOG-v{current}.md")


class KeepaliveCopyTest(unittest.TestCase):
    """页脚说「已配保活」就必须真有保活文件，否则就是拿文案糊弄人。"""

    ROOT = Path(__file__).resolve().parent.parent

    def test_home_cold_note_matches_reality(self):
        page = (self.ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("保活", page, "首页页脚应说明已配保活（否则「唤醒约 1 分钟」还是纯坏消息）")
        self.assertNotIn("之后很快", page, "「之后很快」是没保活时的说法，配了保活就改写实情")
        wf = self.ROOT / ".github" / "workflows" / "keepalive.yml"
        self.assertTrue(wf.exists(), "页脚说配了保活，但 .github/workflows/keepalive.yml 不存在")
        text = wf.read_text(encoding="utf-8")
        self.assertIn("/api/health", text, "手动排查入口要打 /api/health")
        # 2026-12-30：定时保活迁到 Cloudflare Workers Cron（GitHub schedule 实测会被推迟数小时）
        worker_cfg = self.ROOT / "workers" / "keepalive" / "wrangler.jsonc"
        self.assertTrue(worker_cfg.exists(), "定时保活应在 workers/keepalive/wrangler.jsonc")
        self.assertIn("*/10 * * * *", worker_cfg.read_text(encoding="utf-8"),
                      "保活间隔必须是 10 分钟（Render 休眠门槛 15 分钟）")
        worker = self.ROOT / "workers" / "keepalive" / "src" / "index.js"
        self.assertIn("/api/health", worker.read_text(encoding="utf-8"), "保活要打 /api/health")
        # 保活会跑，但平台会推迟（实测两次间隔超过 20 分钟），文案不能写成「热的」
        self.assertNotIn("多数时候是热的", page, "保活会被平台推迟，别承诺「多数时候是热的」")
        self.assertIn("本机跑没有这一步", page, "页脚要给出「本机不受影响」的出路")


class MobileLayoutTest(unittest.TestCase):
    """手机端 390px 能不能用：三栏挤成 576px、按钮被标题盖住，实测踩过。"""

    ROOT = Path(__file__).resolve().parent.parent

    def setUp(self):
        self.chat = (self.ROOT / "web" / "chat.html").read_text(encoding="utf-8")
        self.index = (self.ROOT / "web" / "index.html").read_text(encoding="utf-8")

    def test_chat_has_single_column_breakpoint(self):
        self.assertRegex(self.chat, r"@media\s*\(max-width:\s*920px\)",
                         "缺少手机断点：三栏在 390px 上会撑到 576px")
        start = re.search(r"@media\s*\(max-width:\s*920px\)", self.chat).start()
        block = self.chat[start:start + 1200]
        self.assertIn("grid-template-columns:1fr", block.replace(" ", ""),
                      "手机断点里必须把 .app 改成单列")
        self.assertIn("position:static", block.replace(" ", ""),
                      "手机断点里 header 不能 sticky（会盖住下面的按钮）")

    def test_sidebar_footer_font_is_readable(self):
        m = re.search(r"\.side-foot\{[^}]*\}", self.index)
        self.assertIsNotNone(m, "找不到 .side-foot 规则")
        self.assertIn("font-size:12px", m.group(0), "页脚字号不能低于 12px（实测 11.5px）")


class MobileFirstScreenTest(unittest.TestCase):
    """手机首屏：实测顶部说明占 396px，上传区被挤到 y=708（第二屏）。

    修法只压解释性文字，不动按钮/输入框尺寸；这条测试钉住「别再被改回去」。
    """

    ROOT = Path(__file__).resolve().parent.parent

    def test_topbar_is_compacted_on_small_screens(self):
        index = (self.ROOT / "web" / "index.html").read_text(encoding="utf-8")
        m = re.search(r"@media\s*\(max-width:\s*560px\)\s*\{", index)
        self.assertIsNotNone(m, "缺少 560px 断点")
        block = index[m.end():m.end() + 2000]
        self.assertRegex(block, r"\.topbar\{padding:8px 12px 9px",
                         "手机断点里要收紧 topbar 内边距")
        self.assertIn("#localNote .diff-row>div{display:none}", block,
                      "手机首屏不该整段展开「不调模型」长解释")
        self.assertIn("#localNote::after{content:", block,
                      "长解释压掉后要留一句结论，别让用户只剩一个标签")
        self.assertRegex(block, r"\.drop\{padding:18px 12px",
                         "上传热区在手机上要收紧，但保留可点面积")
        self.assertRegex(block, r"#trustStrip\{padding:5px 8px",
                         "可信度条在手机上要收紧")


class RulesLimitDisclosureTest(unittest.TestCase):
    """页面上拦得住 4500 字，规则页就必须写清这个数——否则用户以为是自己写错了。"""

    ROOT = Path(__file__).resolve().parent.parent

    def test_rules_page_states_the_cap(self):
        html = rules_page.render()
        lim = rubric.limits()
        self.assertIn(str(lim["max_chars"]), html, f"规则页要写出 {lim['max_chars']} 字上限")
        self.assertIn(f"{lim['max_pages']} 页", html, "规则页要写出页数上限")
        self.assertIn("9.2", html)
        self.assertNotIn("<h2>9.2 平台层", html, "9.2 是正文上限，平台层应是 9.3（h3）")


class JdTailorCopyTest(unittest.TestCase):
    """定向改写的界面必须把「没 Key 会怎样」写在按钮旁边，而不是做完才说。"""

    ROOT = Path(__file__).resolve().parent.parent

    def chat(self) -> str:
        return (self.ROOT / "web" / "chat.html").read_text(encoding="utf-8")

    def test_jd_card_and_actions_exist(self):
        s = self.chat()
        for mark in ('id="jdCard"', 'id="jd"', 'id="btnJdFetch"', 'id="btnJdSave"',
                     'id="btnTailor"', 'id="tailorPanel"', 'id="btnExportMd"',
                     'id="btnExportDocx"', 'id="btnRestore"'):
            self.assertIn(mark, s, f"工作台缺少 {mark}")

    def test_no_key_path_says_so(self):
        s = self.chat()
        self.assertIn("没有 Key：只能出缺口清单", s,
                      "没 Key 时必须当场说清只能出清单，不能装作会改句子")

    def test_placeholder_is_highlighted(self):
        s = self.chat()
        self.assertIn("待补充", s, "占位符要在界面上标出来，用户才看得见哪句还缺数据")
        self.assertIn("markPh", s)

    def test_export_points_at_attachment_route(self):
        s = self.chat()
        self.assertIn("/api/chat/export?chat_id=", s)
        # 前端是拼出来的 URL（'&kind=' + kind），文件里没有字面量 kind=docx
        self.assertIn("&kind=", s)
        self.assertIn("'docx'", s)

    def test_batch_pick_reads_the_real_attribute(self):
        # 勾选框是 dataset.role（data-role），写成 [role=pick] 时 querySelector 全落空，
        # 「采纳勾选的」会一条都不提交，而且界面不报错——必须钉住这一处。
        s = self.chat()
        self.assertIn("input[data-role=pick]", s)
        self.assertNotIn("input[role=pick]", s)

    def test_empty_state_shows_how_to_get_in(self):
        # 用户反馈「没看到导入简历的入口」：直接打开 /chat 时，中栏只有一句
        # 「先把简历贴到右边」，而右边是对话流。现在必须先给两条真实可走的路。
        s = self.chat()
        for mark in ('id="startCard"', 'id="linkUpload"', 'id="btnInit"',
                     'id="initText"', "用这段正文开一版"):
            self.assertIn(mark, s)
        # 一条是回评审页上传文件，一条是当场粘正文——两条都要写明条件
        self.assertIn("PDF / Word / 图片", s)
        self.assertIn("≥120 字", s)

    def test_empty_state_hides_controls_that_need_a_doc(self):
        s = self.chat()
        self.assertIn("main.nochat #doc", s)
        self.assertIn(".app.nochat .veracts", s)
        # 没开台时输入框要禁用并改占位符，否则人会对着输入框打字然后收到一句报错
        self.assertIn("先在左边开一版简历，再让它改句子。", s)
        self.assertIn("el.disabled = !!on", s)


class IndexLandingTest(unittest.TestCase):
    """首页第一屏是落地页（v2.11）：先讲清能干什么，再进评审工作台。
    落地页里的数字和承诺都要能在代码里找到依据，不能为了好看编。"""

    ROOT = Path(__file__).resolve().parent.parent

    def index(self) -> str:
        return (self.ROOT / "web" / "index.html").read_text(encoding="utf-8")

    def chat(self) -> str:
        return (self.ROOT / "web" / "chat.html").read_text(encoding="utf-8")

    def test_home_shell_exists_with_entry_points(self):
        s = self.index()
        for mark in ('id="home"', 'id="lpOpen"', 'id="lpPick"', 'id="lpDrop"',
                     'id="lpPaste"', 'id="lpGo"', 'id="lpMode"', 'id="lpErr"',
                     'id="navHome"', 'id="workApp"', 'id="homeTopVer"', 'id="homeVer"'):
            self.assertIn(mark, s, f"落地页缺少 {mark}")
        self.assertIn("顺手改成能投的版本", s, "首屏主张要保留")
        # 落地页的站点链接要指向真实存在的三条信息页路由
        for href in ('href="/rules"', 'href="/privacy"', 'href="/changelog"'):
            self.assertIn(href, s, f"落地页缺少 {href}")

    def test_workbench_starts_hidden_and_is_switchable(self):
        s = self.index()
        self.assertIn('class="app hide" id="workApp"', s,
                      "默认必须先看落地页，工作台不能一上来就占屏")
        for fn in ("function isWorkUrl()", "function setView(work, opts)",
                   "function showWork(opts)", "function showHome()",
                   "setView(isWorkUrl());"):
            self.assertIn(fn, s, f"缺视图切换逻辑 {fn}")

    def test_chat_back_links_open_workbench_not_home(self):
        s = self.chat()
        self.assertNotIn('href="/"', s,
                         "回评审页/去上传简历要带 ?work=1，否则会落到首页而不是工作台")
        self.assertGreaterEqual(s.count('href="/?work=1"'), 3)

    def test_landing_boot_avoids_flashing_the_home_page(self):
        s = self.index()
        self.assertIn("work-boot", s, "带 ?work=1 / #work 进来时要先藏首页，避免闪一下落地页")
        self.assertIn(".work-boot #home{display:none}", s)

    def test_sample_score_uses_the_real_rubric(self):
        # 样例报告是宣传材料，但数字不能瞎写：权重和总分必须和 rubric 一致，
        # 否则用户拿规则页一算就对不上，「可复算」的卖点当场塌掉。
        s = self.index()
        self.assertIn("权重 25 / 25 / 20 / 15 / 15", s)
        self.assertIn("复算 15 + 15 + 10.4 + 11.4 + 10.2 = 62.0 → 62，与总分一致", s)
        self.assertNotIn("0.27 / 0.26 / 0.20 / 0.12 / 0.15", s, "demo 里的旧权重是编的，不能上线")
        self.assertIn("勉强 borderline", s, "62 分对应 borderline，徽章要和 VERDICT 一致")
        self.assertIn("AI 产品经理 · 208 字", s)

    def test_home_does_not_promise_what_the_app_does_not_do(self):
        s = self.index()
        self.assertNotIn("12 小时", s, "公网版重启即清空，没有 12 小时这回事")
        self.assertNotIn("文件不出你的浏览器", s, "文件会被读来提取正文，不能这么写")
        self.assertIn("公网演示版是临时实例", s)

    def test_short_paste_is_stopped_on_the_home_page(self):
        # 落地页粘的正文短于 THIN.min_chars 时，要在首页就地拦下并说明，
        # 不能切到工作台后才报错（人已经换屏了，会以为按钮坏了）。
        s = self.index()
        self.assertIn("if (t.length < THIN.min_chars)", s)
        self.assertIn("文本太短：至少", s)
        self.assertIn("THIN.advisory_max", s)


if __name__ == "__main__":
    unittest.main(verbosity=2)
