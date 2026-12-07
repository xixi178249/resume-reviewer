"""平台层（ATS）自查：把 `config/rubric.yaml` 的 `ats.platforms` 变成**可执行**清单。

为什么单独一个模块：
    文本层（章节/联系方式/乱码/页数）由 check_output 的第 8.1 节校验，视觉层靠截图。
    剩下的是「同一份简历投到不同平台会被怎么拆」——这一层以前完全没有，
    用户只能靠自己试。

三条铁律（测试会守住，改坏就红）：
  1. **判不出来就 `unknown`**：既不许算 `ok`（假安心），也不许算不合格（假警报）。
  2. **只从正文判**：`dates_/sections_/contact_/keywords_/length_` 能从字里看出来；
     版面（`layout_`）、平台表单（`form_`）、文件名（`filename_`）看不出来，一律 `unknown`。
  3. **不写「会被自动淘汰」**：平台规则会变，也不是我们能验证的事实。
     免责那句（经验总结、以投递页面预览为准）由 `to_markdown()` 统一加。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_output  # noqa: E402
import rubric  # noqa: E402

__all__ = ["OK", "MISSING", "UNKNOWN", "STATUS", "evaluate", "summary", "to_markdown"]

OK = "ok"
MISSING = "missing"
UNKNOWN = "unknown"
STATUS = (OK, MISSING, UNKNOWN)

# 「2024.09—2025.06」「2023/07-2024.06」「2022年9月至今」
_DATES_RANGE = re.compile(
    r"(?:19|20)\d{2}\s*[.\-/年·]\s*\d{1,2}"
    r"\s*(?:-|–|—|~|～|至|到)\s*"
    r"(?:(?:19|20)\d{2}\s*[.\-/年·]\s*\d{0,2}|至今|现在|目前|present|now)",
    re.I,
)
# 海外系统要的 MM/YYYY（09/2024）
_DATES_MMYYYY = re.compile(r"(?<![\d/])(?:0?[1-9]|1[0-2])/(?:19|20)\d{2}(?![\d/])")
# 平台按标题分组的常用词根
_STD_SECTIONS = ("教育", "实习", "工作", "项目", "技能")

# 正文里判不出来的三类，理由要写清「为什么判不出」，否则读者以为是系统坏了
_WHY_UNKNOWN = {
    "layout": "版面（分栏、表格、页眉页脚）在正文里看不到，要打开文件或看截图才判得出",
    "form": "这是投递页面上的字段，只能你本人在平台上逐项核对",
    "filename": "文件名不在正文里",
}


def _canon(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _probe_dates_range(text: str) -> tuple[str, str]:
    if _DATES_RANGE.search(text or ""):
        return OK, "正文里有起止年月"
    return MISSING, "正文里找不到「2024.09—2025.06」这类起止年月，只写年份或干脆没写"


def _probe_dates_fmt(text: str) -> tuple[str, str]:
    if _DATES_MMYYYY.search(text or ""):
        return OK, "有 MM/YYYY 格式的日期"
    if _DATES_RANGE.search(text or ""):
        return MISSING, "日期格式不是 MM/YYYY（「2024年9月」这类写法，按固定格式解析的系统可能读不到）"
    return MISSING, "正文里没有 MM/YYYY 格式的日期"


def _probe_sections(text: str) -> tuple[str, str]:
    flat = _canon(text)
    found = [s for s in _STD_SECTIONS if s in flat]
    if len(found) >= 3:
        return OK, f"找到 {len(found)} 类标准章节词根：{'、'.join(found)}"
    missing = [s for s in _STD_SECTIONS if s not in flat]
    return MISSING, (
        f"只找到 {len(found)} 类（{'、'.join(found) or '没有'}），缺 {'、'.join(missing)} 这类标准标题"
    )


def _probe_contact(text: str) -> tuple[str, str]:
    flat = _canon(text)
    if check_output.PHONE_RE.search(flat) or check_output.EMAIL_RE.search(flat):
        return OK, "手机号或邮箱在正文里"
    if "已脱敏" in flat:
        return OK, "联系方式已被脱敏（原文里有，只是发出前被替换了）"
    return MISSING, "正文里没有手机号或邮箱（写在页眉、图片里的，系统一样读不到）"


def _probe_keywords(text: str, job: str) -> tuple[str, str]:
    if not job.strip():
        return UNKNOWN, "没填目标岗位，判不出该覆盖哪些关键词"
    if job.strip() in (text or ""):
        return OK, f"正文里出现了「{job.strip()}」"
    return MISSING, f"正文里没出现「{job.strip()}」，按关键词检索的平台命中率会低"


def _probe_length(text: str) -> tuple[str, str]:
    pages = max(1, round(len(_canon(text)) / check_output.PAGES_CHARS))
    if pages <= 1:
        return OK, f"按 {check_output.PAGES_CHARS} 字/页估算约 1 页"
    return MISSING, f"按 {check_output.PAGES_CHARS} 字/页估算约 {pages} 页"


def _judge(check_id: str, text: str, job: str) -> tuple[str, str]:
    """按 check id 的探针前缀判定。前缀合法性由 rubric.ats_platforms() 保证。"""
    probe = check_id.split("_", 1)[0]
    detail = check_id[len(probe) + 1:]
    if probe == "dates":
        return _probe_dates_fmt(text) if detail == "fmt" else _probe_dates_range(text)
    if probe == "sections":
        return _probe_sections(text)
    if probe == "contact":
        return _probe_contact(text)
    if probe == "keywords":
        return _probe_keywords(text, job)
    if probe == "length":
        return _probe_length(text)
    if probe in _WHY_UNKNOWN:
        return UNKNOWN, _WHY_UNKNOWN[probe]
    raise AssertionError(f"未知探针 {probe!r}（rubric 校验漏了？）")


def evaluate(text: str, job: str = "") -> list[dict]:
    """按配置顺序给出每个平台的逐条状态。

    返回 `[{key, label, note, checks:[{id, text, status, why}]}]`。
    状态只可能是 `ok` / `missing` / `unknown`，没有第四种。
    """
    rows: list[dict] = []
    for key, label, note, checks in rubric.ats_platforms():
        items: list[dict] = []
        for cid, cn in checks.items():
            status, why = _judge(cid, text, job)
            if status not in STATUS:  # 防御：探针写错时必须炸，不许静默当 unknown
                raise AssertionError(f"{cid} 返回了非法状态 {status!r}")
            items.append({"id": cid, "text": cn, "status": status, "why": why})
        rows.append({"key": key, "label": label, "note": note, "checks": items})
    return rows


def summary(rows: list[dict]) -> dict[str, int]:
    """数一下三类各几条（报告首行用）。"""
    out = {OK: 0, MISSING: 0, UNKNOWN: 0}
    for row in rows:
        for c in row.get("checks") or []:
            if c.get("status") in out:
                out[c["status"]] += 1
    return out


_MARK = {OK: "✓", MISSING: "✗", UNKNOWN: "?"}
_WORD = {OK: "已满足", MISSING: "没满足", UNKNOWN: "判不出"}
_KEYWORD_NOTE = "这是同一个问题，下面不在每个平台重复。"


def _keyword_platforms(rows: list[dict]) -> list[str]:
    """哪些平台的关键词检查判成了 missing（它们的 why 是同一句话）。"""
    return [
        row["label"]
        for row in rows
        if any(c.get("id", "").startswith("keywords_") and c.get("status") == MISSING
               for c in row.get("checks") or [])
    ]


def _why_key(why: str) -> str:
    """同一句 why 的归一化形式：空格、换行、全半角空白的差别不算不同理由。

    为什么需要：同一件事由不同平台的探针生成，句子里的空白可能不一致；不归一化
    就会出现「同一句话占了两个编号」，读者反而更难对上。
    """
    return re.sub(r"\s+", " ", why).strip()


def to_markdown(
    rows: list[dict], job: str = "", format_unassessed: int = 0
) -> list[str]:
    """渲染成报告里的一节（不含标题，由 review.py 决定放哪）。

    为什么理由要用编号脚注：关键词那条的 why 是同一句话，逐平台重复 4~5 次，读者
    会以为有 4~5 个问题。现在每句理由只在节末「理由说明」里完整写一次，平台列表
    里只标 `[n]`；同一句理由（归一化后）共用一个号——比以前的「（同上）」更好对，
    因为读者不用往回翻，也不用猜「同上」指的是哪一条。

    format_unassessed 是「版面项有几条没评」（没有页面图时由 review.py 传入）：
    单列在统计行下面，并从「? 条要你自己核」里扣掉——「没看」和「看了但判不出」
    是两件事，混在一个数里会让读者以为真的检查过一遍。
    """
    if not rows:
        return []
    job_s = (job or "").strip()
    cnt = summary(rows)
    # 没有页面图时，平台列表里的版面类检查也不该算进「判过但判不出」的那一栏
    unassessed_rows = 0
    if format_unassessed > 0:
        unassessed_rows = sum(
            1
            for row in rows
            for c in row.get("checks") or []
            if c.get("status") == UNKNOWN
            and str(c.get("id", "")).startswith("layout_")
        )
    judged_unknown = cnt[UNKNOWN] - unassessed_rows
    L: list[str] = []
    stats = (
        f"系统先读一遍，人再读一遍。下面按平台列它在意什么："
        f"✓ {cnt[OK]} 条已满足、✗ {cnt[MISSING]} 条没满足、"
        f"? {judged_unknown} 条要你自己核"
    )
    if format_unassessed > 0:
        stats += f"；另有 {format_unassessed} 条未评（未发送页面图）"
    L.append(stats + "。")
    if format_unassessed > 0:
        # 版面类检查没有页面图就判不了：单列出来，别让读者把它算进「风险」
        L.append(
            f"> 未评（未发送页面图）{format_unassessed} 条：版面、字体、留白这类检查得"
            "看到页面图才判得出，先记「未评」，不算进格式风险；平台列表里对应的版面条"
            "也标「判不出」，就是其中的几条，上面 ? 数不含它们。"
        )
    L.append("")
    if not job_s:
        L.append("> 没填目标岗位，所以「关键词」那几条一律标成「判不出」——不猜。")
        L.append("")
    else:
        # 同一个「没出现岗位关键词」的结论先合并成一条，写在平台列表之前
        hit = _keyword_platforms(rows)
        if hit:
            L.append(
                f"- ✗ 关键词：正文里没出现「{job_s}」——{'、'.join(hit)} 这些靠关键词"
                f"检索的平台会吃亏。{_KEYWORD_NOTE}"
            )
            L.append("")

    why_order: list[str] = []
    why_num: dict[str, int] = {}

    def note(why: str) -> int:
        """返回这句理由的脚注编号；同一句理由（归一化后）共用一个号。"""
        key = _why_key(why)
        if key not in why_num:
            why_order.append(key)
            why_num[key] = len(why_order)
        return why_num[key]

    for row in rows:
        L.append(f"### {row['label']}")
        L.append("")
        L.append(f"> {row['note']}")
        L.append("")
        for c in row["checks"]:
            mark = _MARK[c["status"]]
            word = _WORD[c["status"]]
            if c["status"] == OK:
                L.append(f"- {mark} {word}：{c['text']}")
                continue
            if job_s and c["status"] == MISSING and c["id"].startswith("keywords_"):
                # 已由上面那条总项覆盖，这里只指回去，不再重复整句 why
                L.append(f"- {mark} {word}：{c['text']}（理由见上面的关键词总项）")
                continue
            why = (c.get("why") or "").strip()
            if why:
                # 完整理由只在节末说一次，这里只标编号
                L.append(f"- {mark} {word}：{c['text']}　——　见理由 [{note(why)}]")
            else:
                L.append(f"- {mark} {word}：{c['text']}")
        L.append("")

    if why_order:
        L.append("> 理由说明：")
        for i, why in enumerate(why_order, 1):
            L.append(f"> {i}) {why}")
        L.append("")
    L.append(
        "> 这些是公开信息与实测经验的总结，**不是任何平台的官方文档**；"
        "平台规则会变，最终以你在投递页面看到的预览为准。"
    )
    return L
