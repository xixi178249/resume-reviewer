#!/usr/bin/env python3
"""`GET /rules` 的页面：把 `docs/评分规则.md` 渲染成一页。

为什么单独一个模块：
    server.py 已经 1,900 行，把一整段 HTML 模板塞进去只会更难读。这里只管
    「读 md → 转 HTML → 套外壳」，不碰任何请求状态，便于单测。

为什么要暴露到网页上：
    用户在报告里看到 62 分，第一反应是「凭什么」。让他能就地打开这张表，
    比在 README 里写一段更有效。文档本身由 scripts/gen_rules_doc.py 生成，
    所以页面永远不会与 rubric 配置漂移。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "web"))

import md_render  # noqa: E402

# 版本标签与页脚链接的唯一来源；单独 import 失败也不能让规则页打不开
try:
    import info_pages  # noqa: E402
except Exception:  # noqa: BLE001
    info_pages = None  # type: ignore[assignment]

SOURCE = ROOT / "docs" / "评分规则.md"

_cache: dict[str, str] = {}

# 注意：这里用 str.replace 注入正文，不是 str.format，所以花括号必须写单层。
# v2.7.3 之前写成了 {{ }}，输出到浏览器就是 `:root{{--fg:…}}`——CSS 变量全失效，
# 页面一直是浏览器默认样式，只是没人盯着看才发现。
SHELL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>评分规则 · 简历评审助手</title>
<style>
/* 浅色工具风：底色和评审页一致（#f7f8fa），正文一张白卡，左边一根本页目录。
   目录由页面底部的小脚本从 h2/h3 现扫，不在这里写死——正文来自 rubric.yaml，
   章节会变，写死的目录一定会过期。 */
:root{--bg:#f7f8fa;--panel:#fff;--line:#e6e8ee;--ink:#0f172a;--ink-2:#2b3648;
  --muted:#5b6472;--accent:#2563eb;--soft:#f4f6fa;--radius:14px;
  --shadow:0 1px 2px rgba(15,23,42,.04),0 10px 26px -22px rgba(15,23,42,.3)}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
  font:15px/1.85 system-ui,-apple-system,"PingFang SC","Hiragino Sans GB",
  "Microsoft YaHei","Noto Sans CJK SC",sans-serif}
.wrap{max-width:1080px;margin:0 auto;padding:28px 24px 72px;
  display:grid;grid-template-columns:196px minmax(0,1fr);gap:36px;align-items:start}
.toc{position:sticky;top:24px;font-size:12.5px;line-height:1.55}
.toc b{display:block;font-size:11px;letter-spacing:.7px;color:var(--muted);
  text-transform:uppercase;margin:0 0 8px 9px}
.toc a{display:block;color:var(--ink-2);text-decoration:none;padding:4px 0 4px 9px;
  border-left:2px solid transparent;line-height:1.45}
.toc a:hover{color:var(--accent);border-left-color:var(--accent)}
.toc a.lv3{padding-left:20px;font-size:12px;color:var(--muted)}
main{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);
  padding:30px 34px 26px;box-shadow:var(--shadow);min-width:0}
h1{font-size:26px;line-height:1.35;margin:0 0 4px;font-weight:700;letter-spacing:-.3px}
h2{font-size:18px;margin:34px 0 10px;font-weight:700;padding-top:16px;
  border-top:1px solid var(--line);scroll-margin-top:18px}
h3{font-size:15.5px;margin:20px 0 8px;font-weight:700;scroll-margin-top:18px}
p{margin:10px 0;color:var(--ink-2)}
strong{color:var(--ink)}
code{background:#eef1f6;border-radius:5px;padding:1px 5px;font-size:13px;color:#1f2937;
  font-family:ui-monospace,Menlo,Consolas,monospace;overflow-wrap:anywhere}
pre{background:#0f172a;color:#e6edf6;border-radius:10px;padding:13px 15px;overflow-x:auto;
  font-size:13px;line-height:1.7}
pre code{background:none;color:inherit;padding:0}
table{border-collapse:collapse;width:100%;margin:14px 0;font-size:13.5px}
th,td{border:1px solid var(--line);padding:8px 10px;text-align:left;vertical-align:top}
th{background:var(--soft);font-weight:700;white-space:nowrap;color:var(--ink-2)}
tbody tr:nth-child(even){background:#fbfcfe}
.note{background:#fffbeb;border:1px solid #fde68a;border-left:3px solid #d9a72b;
  padding:11px 14px;margin:16px 0;border-radius:0 8px 8px 0;font-size:14px;color:#4a4132}
ul,ol{margin:10px 0;padding-left:22px;color:var(--ink-2)}
li{margin:4px 0}
nav{margin-top:32px;padding-top:16px;border-top:1px solid var(--line);
  font-size:13px;color:var(--muted);line-height:1.9}
a{color:var(--accent)}
a:hover{color:#1d4ed8}
.ver{font-variant-numeric:tabular-nums;color:var(--muted)}
.cold{color:var(--muted);margin-top:4px;font-size:12.5px}
@media (max-width:900px){
  .wrap{grid-template-columns:1fr;gap:0;padding:0}
  .toc{display:none}
  main{border:0;border-radius:0;padding:20px 16px 24px;box-shadow:none}
  h1{font-size:22px}
  table{font-size:12.5px}
  th,td{padding:6px 8px}
}
</style></head>
<body><div class="wrap">
<aside class="toc" id="toc" aria-label="本页目录"></aside>
<main>
__BODY__
<nav>这份表随 <code>config/rubric.yaml</code> 生成 ·
<a href="/">回评审页</a> · <a href="/chat">在线改简历</a> ·
<a href="/privacy">隐私</a> · <a href="/changelog">更新日志</a> ·
<a href="https://github.com/xixi178249/resume-reviewer/issues" target="_blank" rel="noopener">反馈</a>
<div class="ver">__VERSION_LABEL__</div>
<div class="cold">在线版首次打开约 1 分钟（免费实例冷启动），之后很快。</div>
</nav>
</main>
</div>
<script>
(function(){
  var toc=document.getElementById('toc'); if(!toc||!toc.appendChild) return;
  var hs=document.querySelectorAll('main h2, main h3');
  if(hs.length<3){ toc.style.display='none'; return; }
  var b=document.createElement('b'); b.textContent='本页目录'; toc.appendChild(b);
  for(var i=0;i<hs.length;i++){
    var h=hs[i]; if(!h.id) h.id='sec-'+i;
    var a=document.createElement('a');
    a.href='#'+h.id; a.textContent=(h.textContent||'').trim();
    if(h.tagName==='H3') a.className='lv3';
    toc.appendChild(a);
  }
})();
</script>
</body></html>"""

MISSING = (
    "<p>评分规则文档不可用：既没带上 <code>docs/评分规则.md</code>，"
    "也没法从 <code>config/rubric.yaml</code> 现场生成。"
    "这不影响评审，但说明发布包不完整。</p>"
)


def _body_without_doc() -> str:
    """发布包里没带 `docs/` 时，从 `config/rubric.yaml` 现算一份。

    为什么需要这条路径：`.dockerignore` 把 `docs/` 整目录排除了，线上 `/rules`
    曾经只显示一句「发布包不完整」——「规则公开」这件事在公网版等于没做。
    现算的代价是毫秒级的一次 `gen_rules_doc.render()`，换来「只要 config 在，
    页面就在」；而且现算与提交的 md 出自同一个生成器，不可能漂移。
    """
    try:
        import gen_rules_doc

        return md_render.render(gen_rules_doc.render())
    except Exception:  # noqa: BLE001 - 生成器坏了才允许退化成一句人话
        return MISSING


def render(label: str | None = None) -> str:
    """返回整页 HTML（首次读盘后缓存；文档是生成的，运行期不会变）。

    label 允许调用方（含测试）注入版本标签；不传就现读 VERSION 与 rubric。
    标签读盘失败时 info_pages 会自己降级，不会让规则页 500。
    """
    explicit = label is not None
    if "html" in _cache and not explicit:
        return _cache["html"]
    try:
        body = md_render.render(SOURCE.read_text(encoding="utf-8"))
    except OSError:
        body = _body_without_doc()
    if label is None:
        try:
            label = info_pages.version_label() if info_pages else ""
        except Exception:  # noqa: BLE001
            label = ""
    html = SHELL.replace("__BODY__", body).replace("__VERSION_LABEL__", label)
    # 只有「标签来自文件」的那一版才进缓存，避免测试注入的假标签污染正式页面
    if not explicit:
        _cache["html"] = html
    return html


def reset_cache() -> None:
    """改了 md 之后用（测试与本地调试）。"""
    _cache.clear()
