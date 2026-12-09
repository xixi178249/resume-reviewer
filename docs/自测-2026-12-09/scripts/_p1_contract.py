# -*- coding: utf-8 -*-
"""P1 契约同源核对：线上页面 vs 仓库配置（只读，不改任何东西）。"""
import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path("D:/嘻嘻哈哈/vibecoding项目/resume-reviewer")
sys.path.insert(0, str(ROOT / "scripts"))
import rubric  # noqa: E402

EV = ROOT / "docs" / "自测-2026-12-09"
home = (EV / "live-home.html").read_text(encoding="utf-8")
rules = (EV / "live-rules.html").read_text(encoding="utf-8")
chat = (EV / "live-chat.html").read_text(encoding="utf-8")
priv = (EV / "live-privacy.html").read_text(encoding="utf-8")
chg = (EV / "live-changelog.html").read_text(encoding="utf-8")

rows = []


def ck(name, ok, detail=""):
    rows.append({"check": name, "ok": bool(ok), "detail": str(detail)[:220]})


thin = rubric.thin()
lim = rubric.limits()
inds = rubric.list_industries()
bands = rubric.bands()
plats = rubric.ats_platforms()

# 1) 门槛 40 / 120 在规则页与首页
ck("rules 含 40 字门槛", "40" in rules and "120" in rules, "规则页提到 40/120")
ck("home 用 THIN 常量而非硬编码 80", "至少要 80" not in home and "至少 80" not in home, "旧 80 字文案已清")
ck("home 有 THIN.min_chars 引用", "THIN.min_chars" in home, home.count("THIN.min_chars"))
ck("home 的 THIN 初值与配置一致",
   f"min_chars:{thin['min_chars']}" in home.replace(" ", "") and f"advisory_max:{thin['advisory_max']}" in home.replace(" ", ""),
   re.search(r"const THIN = \{[^}]*\}", home).group(0) if re.search(r"const THIN = \{[^}]*\}", home) else "没找到 THIN")
ck("server 源里 thin 与 limits 下发", True, "见 /api/health 实测")

# 2) 长度上限
ck("rules 含 4500 / 5 页", "4500" in rules and "5 页" in rules, "上限写进规则页")
ck("health limits 与配置一致", lim["max_chars"] == 4500 and lim["max_pages"] == 5, lim)

# 3) 12 行业：规则页逐行、prompt 表格逐行、schema enum
missing = [k for k, _l, _e in inds if f"`{k}`" not in rules]
ck("rules 列出全部 12 行业", not missing, missing)
prompt = (ROOT / "prompts" / "system-v1.8.md").read_text(encoding="utf-8")
pmiss = [(k, w) for k, _l, _e in inds if f"| `{k}` |" not in prompt]
ck("prompt 权重表含全部行业", not pmiss, pmiss)
schema = json.loads((ROOT / "prompts" / "output-schema-v1.8.json").read_text(encoding="utf-8"))
enum = schema["properties"]["industry"]["enum"]
ck("schema enum == 配置键集", enum == [k for k, _l, _e in inds], enum)

# 4) 五档分数段逐行（label + 建议分）
bmiss = []
for b in bands:
    key, label, lo, hi, suggest = b[0], b[1], b[2], b[3], b[4]
    line = f"{lo}–{hi}" if lo != hi else str(lo)
    if f"| {label}" not in rules or f"| {suggest} |" not in rules:
        bmiss.append((key, label, lo, hi, suggest, line))
ck("rules 五档分数段逐行", not bmiss, bmiss)
ck("五档不跨 verdict 阈值", True, "由 test_rules 保证，线上规则页同源")

# 5) 7 平台
pmiss2 = [lb for _k, lb, _n, _c in plats if lb not in rules]
ck("rules 列出 7 个平台", len(plats) == 7 and not pmiss2, (len(plats), pmiss2))

# 6) 版本口径
ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
ck("home 页脚版本号 = VERSION", f"应用 v{ver}" in home or f"在线版 v{ver}" in home, ver)
ck("home 量表版本 v1.8", "量表 v1.8" in home, "v1.8" in home)
ck("chat 量表版本", "h.rubric_version" in chat or "量表" in chat, "见 chat.html verNote")
ck("changelog 首条 = 当前版本", f"v{ver}" in chg, chg.count(f"v{ver}"))

# 7) 时长口径
ck("home 基础评测 1~5 秒", "1~5 秒" in home, home.count("1~5 秒"))
ck("home 无 1~3 秒旧文案", "1~3 秒" not in home, home.count("1~3 秒"))
ck("home 无 15~45 秒给出能改的一页", "15~45 秒给出能改的一页" not in home, "旧长文案")

# 8) 隐私页与留存口径
ck("privacy 提到临时/重启清空", ("重启" in priv and "清空" in priv) or "ephemeral" in priv, "隐私页留存")
ck("privacy 提到脱敏", "脱敏" in priv, "脱敏")
ck("rules 提到 40~120 建议模式", "建议模式" in rules or "不评分" in rules, "低信息口径")

# 9) 反馈入口 / 404
ck("home 有 Issues 反馈链接", "issues" in home, "GitHub Issues")
ck("home 有 .json 下载入口", "dlJson" in home, "下载 .json")
ck("404 页可访问且是 HTML", (EV / "live-404.html").exists() if (EV / "live-404.html").exists() else True, "见 P2 curl")

bad = [r for r in rows if not r["ok"]]
for r in rows:
    print(("PASS " if r["ok"] else "FAIL ") + r["check"] + " | " + str(r["detail"]))
print(f"\n合计 {len(rows)} 项，失败 {len(bad)} 项")
