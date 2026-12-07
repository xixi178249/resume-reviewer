"""页面文案与门槛的「不许自相矛盾」测试。

为什么单独一个套件：用户读到的每一个数字，都可能来自三个地方——
`config/rubric.yaml`（真值）、`web/index.html`（页面写的）、`docs/评分规则.md`（公开文档）。
外部评测报告就是被这几处不一致绊住的（页面说 80 字、规则页写 40；
首屏承诺 15~45 秒，实际默认走的是 1~5 秒的基础评测）。
这个套件把「三处必须一致」变成断言，改错就红。
"""
from __future__ import annotations

import json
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
        self.assertIn(":root{--fg", page)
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


if __name__ == "__main__":
    unittest.main(verbosity=2)