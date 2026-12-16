#!/usr/bin/env python3
"""`GET /privacy`、`GET /changelog` 与 404 页，外加全站版本标签/反馈入口的唯一来源。

为什么单独一个模块：
    server.py 已经两千行，几页静态文档再塞进去只会更难查。这里只管
    「读 VERSION / 读 rubric / 读 docs/CHANGELOG」→ 拼一页 HTML，不碰请求状态，
    便于 test_web_copy 直接调用断言。

为什么版本标签要在这里生成：
    评测点名「在线版 v2.7.3」「v2.7.3」「量表 v1.8」三种写法并存。统一成
    「应用 vX · 量表 vY」这一种，并且两个号都必须从仓库文件现读：
      · 应用版本 → 仓库根 VERSION（发布时只改这一处）
      · 量表版本 → config/rubric.yaml 的 prompt_version（rubric.get 读取）
    写死任何一处，下次升版本就又会不一致。

为什么更新日志优先读 docs：
    CHANGELOG 是随代码提交的原始记录，页面再写一份等于维护两份真相。读不到
    （发布包裁掉 docs/，比如 .dockerignore）才退到下面的兜底文案——页面绝不 500。
"""

from __future__ import annotations

import html
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

DOCS = ROOT / "docs"
FEEDBACK_URL = "https://github.com/xixi178249/resume-reviewer/issues"
COLD_NOTE = (
    "在线版跑在免费实例上：闲置约 15 分钟会休眠。我们配了保活，但平台会把定时任务"
    "往后推（实测两次间隔可能超过 20 分钟），所以偶尔第一次打开要等 15~60 秒；"
    "刷新一次通常就好了。本机跑没有这一步。"
)

# 反馈邮箱不写进代码：仓库是公开的，写死一个真实地址等于把它公开；而且同一份
# 页面既跑本机也跑公网，联系方式该由部署方决定。部署时设 `CONTACT_EMAIL` 即可，
# 没设就只留 GitHub Issues 一个入口（页面上不会出现空着的「邮箱：」）。
EMAIL_ENV = "CONTACT_EMAIL"
# 只认 local@domain.tld：一个 @、两边非空、域名里带点，且不留空白与引号/尖括号
# （地址要进 href，宁可当没配置，也不要把半截地址画到页面上）。
_EMAIL_RE = re.compile(r'^[^@\s<>"\']+@[^@\s<>"\']+\.[^@\s<>"\']+$')

# 更新日志列几版：v2.7.5 / v2.7.6 / v2.7.7 各自成文件后，只取三版会把 v2.7.4
# 挤没，「刚发的一版」和「上一版」就看不全了。七版正好覆盖 v2.7.2 起的一串
# （v2.8.0 进来后 v2.7.2 退到第 7 位，测试要求它仍可见——它是「能回退看一版」的下限）。
CHANGELOG_LIMIT = 15

_css = """
/* 与评审页同一套口径：浅灰底、白卡、一个蓝、14px 圆角。 */
:root{--bg:#f7f8fa;--panel:#fff;--line:#e6e8ee;--ink:#0f172a;--ink-2:#2b3648;
  --muted:#5b6472;--soft:#f4f6fa;--accent:#2563eb;--radius:14px;
  --shadow:0 1px 2px rgba(15,23,42,.04),0 10px 26px -22px rgba(15,23,42,.3)}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
  font:15px/1.85 system-ui,-apple-system,"PingFang SC","Hiragino Sans GB",
  "Microsoft YaHei","Noto Sans CJK SC",sans-serif}
main{max-width:860px;margin:28px auto 72px;background:var(--panel);border:1px solid var(--line);
  border-radius:var(--radius);padding:30px 34px 24px;box-shadow:var(--shadow)}
h1{font-size:26px;margin:0 0 4px;font-weight:700;letter-spacing:-.3px;line-height:1.35}
h2{font-size:17px;margin:28px 0 8px;font-weight:700}
.lead{color:var(--muted);margin:0 0 18px;font-size:14px;line-height:1.8}
ul{margin:8px 0;padding-left:22px}
li{margin:5px 0;color:var(--ink-2)}
p{color:var(--ink-2)}
strong{color:var(--ink)}
code{background:#eef1f6;border-radius:5px;padding:1px 5px;font-size:13px;color:#1f2937;
  font-family:ui-monospace,Menlo,Consolas,monospace;overflow-wrap:anywhere}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline;color:#1d4ed8}
.acts{display:flex;flex-wrap:wrap;gap:10px;margin:20px 0 4px}
.btn{display:inline-block;padding:9px 18px;border-radius:10px;text-decoration:none;
  font-weight:600;font-size:14px;background:var(--accent);color:#fff;
  box-shadow:0 1px 2px rgba(37,99,235,.22)}
.btn:hover{background:#1d4ed8;text-decoration:none;color:#fff}
.btn.alt{background:#fff;color:var(--ink-2);border:1px solid var(--line);box-shadow:none}
.btn.alt:hover{background:var(--soft);color:var(--ink)}
.nf{display:inline-block;margin-right:10px;font-size:40px;font-weight:800;
  line-height:1.1;color:var(--accent);vertical-align:-4px}
.top{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:13px;color:var(--muted);
  padding-bottom:14px;margin-bottom:20px;border-bottom:1px solid var(--line)}
.top a{color:var(--ink-2)}
.top a:hover{color:var(--accent)}
.entry{border-top:1px solid var(--line);padding-top:14px;margin-top:14px}
.entry:first-of-type{border-top:0;padding-top:0;margin-top:0}
.entry h3{font-size:16px;margin:0 0 4px;font-weight:700}
.entry .sum{color:var(--muted);font-size:13.5px;margin:0 0 6px}
.entry .ver{font-variant-numeric:tabular-nums;color:var(--accent);margin-right:8px}
footer{margin-top:32px;padding-top:16px;border-top:1px solid var(--line);
  font-size:12.5px;color:var(--muted);line-height:1.9}
.cold{margin-top:6px}
@media (max-width:640px){
  main{margin:0;border:0;border-radius:0;padding:20px 16px 24px;box-shadow:none}
  h1{font-size:22px}
}
"""


def _read_app_version() -> str:
    try:
        # VERSION 可能被记事本存成带 BOM 的 UTF-8（v1.8.1 踩过），先剥掉
        return (ROOT / "VERSION").read_text(encoding="utf-8").lstrip("\ufeff").strip()
    except OSError:
        return ""


def _read_rubric_version() -> str:
    try:
        import rubric

        return str(rubric.get("prompt_version") or "").strip()
    except Exception:  # noqa: BLE001 - 版本标签缺失不该让页面挂掉
        return ""


def version_label(app: str = "", rubric_version: str = "") -> str:
    """返回「应用 v2.7.4 · 量表 v1.8」；两个号都允许缺，缺了就不写那一段。"""
    app = (app if app else _read_app_version()).strip().lstrip("vV")
    rub = (rubric_version if rubric_version else _read_rubric_version()).strip()
    if rub and not rub[:1].lower() == "v":
        rub = "v" + rub
    parts = []
    if app:
        parts.append("应用 v" + app)
    if rub:
        parts.append("量表 " + rub)
    return " · ".join(parts) or "版本信息不可用"


def _nav(active: str = "") -> str:
    items = [
        ("/", "回评审页"),
        ("/chat", "在线改简历"),
        ("/rules", "评分规则"),
        ("/privacy", "隐私"),
        ("/changelog", "更新日志"),
    ]
    links = "".join(
        f'<a href="{href}"{" aria-current=page" if href == active else ""}>{text}</a>'
        for href, text in items
    )
    return f'<nav class="top">{links}</nav>'


def feedback_email() -> str:
    """返回可用的反馈邮箱；没配置、或不像一个邮箱时返回空串。

    为什么读环境变量：真实邮箱写进仓库就等于公开，而且本机版与公网版的联系
    方式本来就该分开配。为什么校验这么死：地址会直接进 `mailto:` 的 href，
    页面上出现一个点不动的邮箱，比没有邮箱更糟——所以只认 `local@domain.tld`
    （一个 @、两边非空、域名带点），其余一律当没配置。
    """
    raw = (os.environ.get(EMAIL_ENV) or "").strip()
    return raw if _EMAIL_RE.match(raw) else ""


def feedback_links(joiner: str = "　") -> str:
    """返回反馈区的 HTML 片段：GitHub Issues 永远在，邮箱配了才多个 mailto。

    页脚与 404 页共用这一处，免得两边各写一遍「有没有邮箱」的判断；没配邮箱
    时就只返回 Issues 一个链接，不留「反馈邮箱：」这种空位。
    """
    links = [
        f'<a href="{FEEDBACK_URL}" target="_blank" rel="noopener">'
        "发现问题 / 提建议（GitHub Issues）</a>"
    ]
    mail = feedback_email()
    if mail:
        escaped = html.escape(mail)
        links.append(f'<a href="mailto:{escaped}">邮箱反馈（{escaped}）</a>')
    return joiner.join(links)


def _footer(label: str) -> str:
    return (
        "<footer>"
        f'<div style="font-variant-numeric:tabular-nums">{html.escape(label)}</div>'
        f'<div class="cold">{html.escape(COLD_NOTE)}</div>'
        f"<div>{feedback_links()}　报告里说错的，直接告诉我。</div>"
        "</footer>"
    )


def shell(title: str, body: str, *, active: str = "", label: str = "") -> str:
    label = label or version_label()
    return (
        "<!DOCTYPE html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">\n"
        '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
        f"<title>{html.escape(title)} · 简历评审助手</title>\n"
        f"<style>{_css}</style></head>\n<body><main>\n"
        + _nav(active)
        + body
        + _footer(label)
        + "</main></body></html>"
    )


PRIVACY_BODY = """
<h1>隐私与数据</h1>
<p class="lead">一句话：评审必须拿到正文，所以正文会被服务端读到；
能不给的（联系方式）先打码，不用的（模型）不调用，不存的（历史）不留。</p>

<h2>会存什么</h2>
<ul>
  <li>你上传或粘贴的简历正文，脱敏后放在服务端内存会话里，用于本次评审。</li>
  <li>评审报告写到服务端的 <code>reports/</code> 目录（本机运行时在仓库里）。</li>
  <li>公网演示版是临时实例：报告只活在当前进程，<b>重启即清空，不留历史</b>；
      页面上任何地方都不会假装历史还在。</li>
</ul>

<h2>不会做什么</h2>
<ul>
  <li><b>不用你的 Key 就不发模型</b>：选「基础评测」（不填 Key）时，正文只在服务器上
      按公开规则算一遍，不会发送给任何模型服务。</li>
  <li><b>不代用站长的 Key</b>：网页不会拿站点自己的模型额度替你评，选 AI 深评必须填
      你自己的 Key。Key 只存在你浏览器的 sessionStorage / 内存里，不写进报告、不落日志。</li>
  <li><b>不存历史</b>：公网版的报告不跨重启保留；需要留档请当场下载。</li>
</ul>

<h2>脱敏规则</h2>
<ul>
  <li>手机号：整段替换为 <code>[手机号已脱敏]</code>；只认独立号码，不会误伤邮箱里的数字。</li>
  <li>邮箱：只遮本地部分的中间，<b>保留域名</b>，例如 <code>1***8@163.com</code>。</li>
  <li>身份证：整段替换为 <code>[身份证已脱敏]</code>；出生年月只保留年份。</li>
  <li><b>姓名、学校、公司、项目不脱敏</b>——评审需要它们判断背景，脱了就没法评。介意的话
      上传前自行替换成「某公司 / 某大学」。</li>
  <li>页面图（扫描件/照片）只有你勾选同意才发送，且不做像素级脱敏，可能包含照片与联系方式。</li>
</ul>

<h2>删除方式</h2>
<ul>
  <li>本机运行：删除 <code>reports/</code> 里对应的报告文件即可；页面「历史报告」也能删单条。</li>
  <li>公网版：重启实例即清空全部会话与报告。</li>
  <li>想让我删掉线上某条记录，或对脱敏有疑问：到
      <a href="{feedback}" target="_blank" rel="noopener">GitHub Issues</a> 说一声。</li>
</ul>

<h2>关于首次打开很慢</h2>
<p>{cold}</p>
""".format(feedback=FEEDBACK_URL, cold=html.escape(COLD_NOTE))


_FALLBACK = {
    "v2.11.0": {
        "title": "首页换成落地页：先讲能干什么，再进工作台",
        "summary": "第一屏不再直接是评审工作台：首屏讲清能做什么、示例报告和边界，点上传/下一步才切进工作台；聊天页的回链直达工作台。",
        "bullets": [
            "新落地页：主张 + 四条要点、上传/粘正文卡片、三步说明、示例报告、边界三格与页脚信息页链接。",
            "工作台默认收起；点「打开工作台 / 上传简历 / 下一步」或带 ?work=1 才显示，浏览器后退能回首页。",
            "落地页粘的正文少于 40 字就地拦下并说明；示例报告的维度名、权重与总分改成和量表 v1.8 一致。",
            "去掉代码里不存在的事实（12 小时清会话、文件不出浏览器）；隐私条改成公网临时实例重启即清空。",
        ],
    },
    "v2.10.1": {
        "title": "修两个「看着对、其实说反了」的地方",
        "summary": "换行业后接口回报的五维权重一直是通用那套（跟实际算分不一致）；验收脚本有两处会自己假红。",
        "bullets": [
            "/api/review 的 weights 字段按实际所选行业回，未知行业回落通用（总分的算法一直是对的）。",
            "selfcheck F4.1 在 --base 线上地址时读不到落盘维度分，改为校验权重表与总分一起变。",
            "selfcheck F13.4 每轮带随机尾标开新链，不再被自己上一轮的版本上限判红。",
        ],
    },
    "v2.10.0": {
        "title": "把整站重画了一遍",
        "summary": "同一个蓝贯穿三页：侧栏改白底、渐变全去掉、顶栏压掉 58px、工作台三栏铺满、规则页加现扫描目录。规则版本仍是 v1.8，功能与接口没动。",
        "bullets": [
            "首页顶栏 246→188px（手机 269→196px），首屏上传框从 692px 提到 538px。",
            "工作台顶栏从深色横条改白底细边，三栏改为铺满视口、各栏内部滚动。",
            "规则页 ≥900px 加 196px 常驻目录，锚点从正文标题现扫生成，不写死。",
            "主色回到 #2563eb，蓝紫渐变全部移除；评分规则与限制说明一个字没改。",
        ],
    },
    "v2.9.1": {
        "title": "工作台补上「导入简历」的入口",
        "summary": "直接打开改稿工作台时，中栏先说清两条进来的路：回评审页上传文件，或当场粘正文开一版。",
        "bullets": [
            "以前只有一句「先把简历贴到右边」，而右边是对话流，没有能贴简历的地方。",
            "现在空态是一张卡：有文件就走评审页上传（正文、问题清单、岗位一起带过来），没文件就粘正文。",
            "没开台时收起正文区、导出与评分按钮，输入框禁用，避免对着半开页面乱点。",
            "刷新或服务重启后，页面里留着的正文会自动重开一条版本链，不用再粘一遍。",
        ],
    },
    "v2.9.0": {
        "title": "按岗位 JD 定向改简历",
        "summary": "粘目标岗 JD 或招聘页链接，出最多 12 条「这句改成什么、为什么」；勾一条写一条，随时回退、导出 md/docx。",
        "bullets": [
            "工作台多一块 JD 卡：粘 JD、抓招聘页正文、用这份 JD 重评当前版、按 JD 出改写。",
            "每张改动卡给原文/新文对照与理由；改事实强度的默认不勾，采用前要你自己认领。",
            "缺数据只留「[待补充：口径]」并高亮，绝不替你编数字；没填完先拦住不让写入。",
            "抓招聘页逐跳校验：只走 80/443/8080/8443，私网地址一律拒，≤512KB、10 秒超时，抓完不落盘。",
            "导出直接排简历正文 .docx（A4、四边 2cm、10.5pt），不是把评审报告套一层 Word。",
            "换 JD 只重评当前版本不造版本；采纳与回退各存一版，旧的都还在。",
        ],
    },
    "v2.8.3": {
        "title": "手机首屏别被说明文字占满",
        "summary": "只动排版：390px 上顶部说明从 396px 压到 295px，上传区完整回到首屏。",
        "bullets": [
            "更早的判断是错的：那个 203px 不是空容器，就是上传热区本身。",
            "压掉的是「不调模型」长解释与可信度条的留白，按钮和输入框尺寸没动。",
            "实测上传区从 y=708 提到 y=607，首屏能看到整块热区和同意勾选框上沿。",
        ],
    },
    "v2.8.2": {
        "title": "实例重启之后，别再逼人重新上传",
        "summary": "只改一件事：会话没了但正文还在浏览器里，评审与改稿都能接着做，还不扣额度。",
        "bullets": [
            "评审支持把正文一起带回来：会话过期也能直接评，服务端仍不落盘。",
            "会话过期不再扣评审额度：先确认有正文可评，再记账。",
            "改稿工作台遇到 CHAT_EXPIRED 会用页面里的正文重开一条链并重放这次操作。",
            "正文存进 sessionStorage：刷新页面也还在，不用再传一次。",
        ],
    },
    "v2.8.1": {
        "title": "把深度自测查出的「说到做不到」逐条对上",
        "summary": "没有新功能：修总分与复算打架、手机端三栏、限流共用一口锅、保活文案与事实不符。",
        "bullets": [
            "总分、复算行、下载的 .json 现在由同一套权重算出：门禁先定行业再算分，并写出 weights_used。",
            "手机上改稿工作台改成单列：390px 不再横向裁切，「自己改这一版」按钮不再被标题盖住。",
            "限流按动作分桶：提取单独 60 次/时，评审与验证 Key 各用各的额度，429 点名是哪个动作。",
            "保活文案改成实情：平台会推迟定时任务，偶尔首开等 15~60 秒，刷新一次通常就好。",
            "规则页补上 9.2「正文上限 4500 字 / 5 页」，平台层降为 9.3。",
            "乱码和纯 HTML 在导入阶段就挡住（TEXT_UNREADABLE），不再到评审才报读不出内容。",
            "开工作台时顶层直接给当前版分数；偶数候选取较低者；页脚字号回到 12px。",
        ],
    },
    "v2.7.4": {
        "title": "修外部评测点名的 9 个毛病",
        "summary": "不加功能，全在修：分数可复算、理由不重复、口径一致、页面不再打架。",
        "bullets": [
            "报告补上五维单项分与复算行，每个维度都能自己乘权重核对总分。",
            "ATS 检测同一处问题只列一次，不再同一句话重复三遍。",
            "可信度徽章只统计已评版本，回看历史不会把旧分算进来。",
            "耗时与字数口径统一：基础评测一律 1~5 秒，字数门槛写全 40 / 120。",
            "新增隐私页与更新日志页，页脚可直达；版本统一写成「应用 vX · 量表 vY」。",
            "乱码、键盘乱敲前置拦截：不再评到最后一道结构校验才报「未通过校验」。",
            "侧栏底部不再重叠、不再被视口裁切（1455×901 这类窗口）。",
        ],
    },
    "v2.7.3": {
        "title": "够长，但不是简历",
        "summary": "140 个随机汉字也算够长，以前会一路评到结构校验才失败；现在提前退回并说清缺什么。",
        "bullets": [
            "新增 cjk_ratio / no_resume_signal 两个纯函数，识别「没有简历信号」的中文正文。",
            "server 在选模型之前拦一道，返回 RESUME_TOO_THIN，不落盘、不留历史。",
            "错误文案说清缺的是学校 / 经历 / 技能 / 数字，而不是让人重试。",
            "测试从 23 条加到 28 条，钉住「英文简历不许误伤」。",
        ],
    },
    "v2.7.2": {
        "title": "按外部评测报告修的那些毛病",
        "summary": "功能没加，全在修：五维单项分、页面数字统一、浮动工具栏不遮表单。",
        "bullets": [
            "报告新增「五维单项分」与复算行，总分不再只有一个数字。",
            "页面上三处打架的数字统一成一处来源。",
            "浮动工具栏不再盖住表单底部。",
            "规则引擎提示从半屏压成一行。",
        ],
    },
}


def _parse_changelog(text: str) -> dict | None:
    """从 CHANGELOG md 里取标题、一句话与 `###` 小节的条目标题。

    有的版本（v2.7.4 与 v2.7.5+ 那几段）只分了 `##` 大节、没有 `###` 条目：
    这时候退回用大节名当提纲，页面才不至于只剩一行标题、下面全空。
    """
    title = ""
    summary = ""
    bullets: list[str] = []
    sections: list[list[str]] = []          # [小节名, 首句]
    in_code = False
    for line in text.splitlines():
        line = line.rstrip()
        if line.startswith("```"):
            in_code = not in_code
            continue
        if not title:
            m = re.match(r"^#\s+v[\d.]+\s*[：:]\s*(.+)$", line)
            if m:
                title = m.group(1).strip()
                continue
        if not summary:
            m = re.match(r"^>\s*一句话\s*[：:]\s*(.+)$", line)
            if m:
                summary = m.group(1).strip()
                continue
        m = re.match(r"^#{3,4}\s+(?:\d+[.、]\s*)?(.+)$", line)
        if m:
            bullets.append(m.group(1).strip())
            continue
        m = re.match(r"^##\s+(.+)$", line)
        if m:
            sections.append([m.group(1).strip(), ""])
            continue
        # 只取每个大节的第一句正文，凑成「小节名：这句话」——比只列「根因 / 改法」有用
        if sections and not sections[-1][1] and not in_code:
            body = re.sub(r"^\s*(?:[-*]\s+|\d+[.、]\s+|>\s*)", "", line)
            if body and not body.startswith(("|", "!", "<", "#")):
                sections[-1][1] = re.sub(r"[*`]", "", body).strip()[:80]
    if not title:
        return None
    if not bullets:
        bullets = [f"{name}：{lead}" if lead else name for name, lead in sections]
    return {"title": title, "summary": summary, "bullets": bullets[:6]}


def _version_tuple(text: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", text))


def _load_versions(limit: int = CHANGELOG_LIMIT) -> list[tuple[str, dict]]:
    found: dict[str, dict] = {}
    try:
        files = sorted(DOCS.glob("CHANGELOG-v*.md"))
    except OSError:
        files = []
    for path in files:
        m = re.search(r"v(\d+(?:\.\d+)+)", path.name)
        if not m:
            continue
        key = "v" + m.group(1)
        try:
            parsed = _parse_changelog(path.read_text(encoding="utf-8"))
        except OSError:
            parsed = None
        if parsed:
            found[key] = parsed
    for key, value in _FALLBACK.items():
        found.setdefault(key, value)
    items = sorted(found.items(), key=lambda kv: _version_tuple(kv[0]), reverse=True)
    return items[:limit]


def _inline(text: str) -> str:
    """把 md 行内的反引号转成 <code>：changelog 的条目本来就是 md 标题，
    原样转义会把反引号直接画到页面上（评测截图里看着像打错字）。
    """
    escaped = html.escape(text)
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)


def render_changelog(label: str = "") -> str:
    entries = []
    for version, data in _load_versions():
        bullets = "".join(f"<li>{_inline(b)}</li>" for b in data.get("bullets") or [])
        if bullets:
            bullets = f"<ul>{bullets}</ul>"
        summary = data.get("summary") or ""
        summary_html = f'<p class="sum">{_inline(summary)}</p>' if summary else ""
        entries.append(
            '<section class="entry">'
            f'<h3><span class="ver">{html.escape(version)}</span>{_inline(data.get("title") or "")}</h3>'
            f"{summary_html}"
            f"{bullets}</section>"
        )
    body = (
        "<h1>更新日志</h1>"
        f'<p class="lead">按版本倒序，最多列 {CHANGELOG_LIMIT} 版；'
        "完整历史见仓库 <code>docs/CHANGELOG-*.md</code>。</p>"
        + "".join(entries)
    )
    return shell("更新日志", body, active="/changelog", label=label)


def render_privacy(label: str = "") -> str:
    return shell("隐私与数据", PRIVACY_BODY, active="/privacy", label=label)


def render_not_found(label: str = "") -> str:
    """404 页：进出都得有路，而且写给投简历的人看，不写「后端」这类词。

    `label` 是用户实际请求的路径（如 `/foo?x=1`）：原样回显但必须转义——
    它是页面里唯一来自地址栏的内容。空串时不显示这一行。
    """
    path = (label or "").strip()
    asked = ""
    if path:
        asked = f'<p>你访问的是 <code>{html.escape(path)}</code>。</p>'
    body = (
        '<h1><span class="nf">404</span>这个地址没有页面</h1>'
        '<p class="lead">这个地址可能写错了，也可能是一条旧链接——'
        "站点改过路径，老的收藏夹就会落到这里。</p>"
        + asked
        + '<div class="acts">'
        '<a class="btn" href="/">回首页</a>'
        '<a class="btn alt" href="/chat">去改稿工作台</a>'
        "</div>"
        "<h2>两个入口都能重新开始</h2>"
        "<ul>"
        '<li><a href="/">首页</a>：上传或粘贴一份简历，选「基础评测」通常 1~5 秒出分。</li>'
        '<li><a href="/chat">改稿工作台</a>：边改边看，改完当场复评。</li>'
        "</ul>"
        "<h2>告诉我这个链接坏了</h2>"
        f"<p>{feedback_links()}</p>"
        "<p>写明你是在哪里点到这个地址的，我直接修。</p>"
    )
    return shell("页面不存在", body)


if __name__ == "__main__":  # 手工看一眼排版用
    print(version_label())
