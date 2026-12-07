#!/usr/bin/env python3
"""`GET /privacy` 与 `GET /changelog` 两页，外加全站版本标签的唯一来源。

为什么单独一个模块：
    server.py 已经两千行，两页静态文档再塞进去只会更难查。这里只管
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
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

DOCS = ROOT / "docs"
FEEDBACK_URL = "https://github.com/xixi178249/resume-reviewer/issues"
COLD_NOTE = "在线版首次打开约 1 分钟（免费实例冷启动），之后就快了。"

_css = """
:root{--fg:#1f2328;--muted:#5b6470;--line:#e3e6ea;--bg:#fff;--soft:#f6f7f9;--accent:#0b63c5}
*{box-sizing:border-box}
body{margin:0;background:var(--soft);color:var(--fg);
  font:15px/1.9 system-ui,-apple-system,"PingFang SC","Hiragino Sans GB",
  "Microsoft YaHei","Noto Sans CJK SC",sans-serif}
main{max-width:880px;margin:24px auto 64px;background:var(--bg);border:1px solid var(--line);
  border-radius:12px;padding:28px 32px}
h1{font-size:24px;margin:0 0 6px;font-weight:700}
h2{font-size:17px;margin:26px 0 8px;font-weight:700}
.lead{color:var(--muted);margin:0 0 18px}
ul{margin:8px 0;padding-left:22px}
li{margin:5px 0}
code{background:#eef0f3;border-radius:4px;padding:1px 5px;font-size:13px;
  font-family:ui-monospace,Menlo,Consolas,monospace;overflow-wrap:anywhere}
a{color:var(--accent)}
.top{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:13px;color:var(--muted);
  padding-bottom:14px;margin-bottom:18px;border-bottom:1px solid var(--line)}
.top a{text-decoration:none}
.top a:hover{text-decoration:underline}
.entry{border-top:1px solid var(--line);padding-top:12px;margin-top:12px}
.entry:first-of-type{border-top:0;padding-top:0;margin-top:0}
.entry h3{font-size:16px;margin:0 0 4px}
.entry .sum{color:var(--muted);font-size:13.5px;margin:0 0 6px}
.entry .ver{font-variant-numeric:tabular-nums;color:var(--accent);margin-right:8px}
footer{margin-top:30px;padding-top:14px;border-top:1px solid var(--line);
  font-size:12.5px;color:var(--muted);line-height:1.8}
.cold{margin-top:6px}
@media (max-width:640px){main{margin:0;border:0;border-radius:0;padding:20px 16px}}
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


def _footer(label: str) -> str:
    return (
        "<footer>"
        f'<div style="font-variant-numeric:tabular-nums">{html.escape(label)}</div>'
        f'<div class="cold">{html.escape(COLD_NOTE)}</div>'
        f'<div><a href="{FEEDBACK_URL}" target="_blank" rel="noopener">发现问题 / 提建议（GitHub Issues）</a>'
        "　报告里说错的，直接告诉我。</div>"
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
    """从 CHANGELOG md 里取标题、一句话与 `###` 小节的条目标题。"""
    title = ""
    summary = ""
    bullets: list[str] = []
    for line in text.splitlines():
        line = line.rstrip()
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
    if not title:
        return None
    return {"title": title, "summary": summary, "bullets": bullets[:6]}


def _version_tuple(text: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", text))


def _load_versions(limit: int = 3) -> list[tuple[str, dict]]:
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
        entries.append(
            '<section class="entry">'
            f'<h3><span class="ver">{html.escape(version)}</span>{_inline(data.get("title") or "")}</h3>'
            f'<p class="sum">{_inline(summary)}</p>'
            f"{bullets}</section>"
        )
    body = (
        "<h1>更新日志</h1>"
        '<p class="lead">只列最近三版；完整历史见仓库 <code>docs/CHANGELOG-*.md</code>。</p>'
        + "".join(entries)
    )
    return shell("更新日志", body, active="/changelog", label=label)


def render_privacy(label: str = "") -> str:
    return shell("隐私与数据", PRIVACY_BODY, active="/privacy", label=label)


if __name__ == "__main__":  # 手工看一眼排版用
    print(version_label())
