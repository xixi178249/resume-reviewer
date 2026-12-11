"""JD 定向改写的协议：模型交「原句 → 新句 + 为什么 + 补了哪些词」，代码逐条验。

和对话补丁（patch_protocol）共用同一套守卫，这是刻意的：
「不许编造」如果各写一份，早晚会出现"聊天里拦住、定向改写里放过去"的裂缝。
真正新的东西只有三件：
1. 一次可以给到 12 条（整份简历定向改，5 条不够）；
2. 每条要带 keywords，让用户看见"这句是为了命中哪个词改的"；
3. 解析失败按条丢弃，不整体报错——12 条里坏 1 条不该让另外 11 条白跑。
"""
from __future__ import annotations

import json
import re

import patch_protocol

MAX_CHANGES = 12
MAX_SUMMARY = 600


class TailorFormatError(ValueError):
    """模型返回的东西不是可用的改写结构。"""


def _strip_fence(raw: str) -> str:
    text = (raw or "").strip()
    m = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    return (m.group(1) if m else text).strip()


def parse(raw: str) -> tuple[str, list[dict], list[str]]:
    """返回 (summary, changes, problems)。changes 每项字段已校验并截断。"""
    body = _strip_fence(raw)
    if not body:
        raise TailorFormatError("模型返回了空内容")
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise TailorFormatError(f"不是合法 JSON：{exc.msg}") from exc

    if isinstance(data, list):
        data = {"summary": "", "changes": data}
    if not isinstance(data, dict):
        raise TailorFormatError("顶层既不是对象也不是数组")

    summary = data.get("summary")
    summary = summary.strip()[:MAX_SUMMARY] if isinstance(summary, str) else ""
    raw_changes = data.get("changes")
    if not isinstance(raw_changes, list):
        raise TailorFormatError("缺少 changes 数组")

    problems: list[str] = []
    changes: list[dict] = []
    for i, item in enumerate(raw_changes, 1):
        if not isinstance(item, dict):
            problems.append(f"第 {i} 条不是对象")
            continue
        quote = item.get("quote")
        new_text = item.get("new_text")
        why = item.get("why")
        if not isinstance(quote, str) or not quote.strip():
            problems.append(f"第 {i} 条缺 quote")
            continue
        if not isinstance(new_text, str):
            problems.append(f"第 {i} 条缺 new_text")
            continue
        quote = quote.strip()
        new_text = new_text.strip()
        if len(quote) > patch_protocol.MAX_QUOTE:
            problems.append(f"第 {i} 条 quote 超过 {patch_protocol.MAX_QUOTE} 字")
            continue
        if len(new_text) > patch_protocol.MAX_NEW_TEXT:
            problems.append(f"第 {i} 条 new_text 超过 {patch_protocol.MAX_NEW_TEXT} 字")
            continue
        kw = item.get("keywords")
        keywords = []
        if isinstance(kw, list):
            keywords = [str(k).strip()[:24] for k in kw if str(k).strip()][:6]
        changes.append({
            "quote": quote,
            "new_text": new_text,
            "why": (why.strip()[:patch_protocol.MAX_WHY] if isinstance(why, str) else ""),
            "keywords": keywords,
        })
    if not changes:
        raise TailorFormatError("；".join(problems) or "一条可用的改动都没有")
    if len(changes) > MAX_CHANGES:
        problems.append(f"模型给了 {len(changes)} 条，只保留前 {MAX_CHANGES} 条")
        changes = changes[:MAX_CHANGES]
    return summary, changes, problems


def to_patches(text: str, changes: list[dict]) -> tuple[list[patch_protocol.Patch], list[dict]]:
    """把通过校验的改动变成补丁对象；原文里定位不到的当场丢掉并说明原因。

    不猜位置、不做模糊对齐：定位不到就是"模型记错了原句"，
    让它改别处比硬塞进简历安全得多。
    """
    patches: list[patch_protocol.Patch] = []
    dropped: list[dict] = []
    for i, ch in enumerate(changes, 1):
        if patch_protocol.locate(text, ch["quote"]) is None:
            dropped.append({
                "index": i,
                "quote": ch["quote"][:80],
                "reason": "原文里找不到这句话，可能是模型改写时记错了",
            })
            continue
        p = patch_protocol.Patch(
            id=f"t{i}",
            quote=ch["quote"],
            new_text=ch["new_text"],
            why=ch.get("why") or "",
        )
        p.problems = [msg for msg in (ch.get("problems") or [])]
        p.keywords = list(ch.get("keywords") or [])
        p.category = _category(p, text)
        # 软问题（权属升级/删段）已经摆到面板上让用户逐条勾选了，勾了就是确认；
        # 硬问题（凭空多出数字）仍然由 apply_patches 拦住，这里不替它做主。
        p.needs_user_confirm = any(
            i["severity"] == "soft" for i in patch_protocol.fact_issues(p, text)
        )
        patches.append(p)
    return patches, dropped


def _category(p: patch_protocol.Patch, text: str) -> str:
    """只动了标点/空白就算排版。用户看的是内容改进，别把调空格混进"改了 8 条"。"""
    if "".join(p.quote.split()) == "".join(p.new_text.split()):
        return "layout"
    # 去掉纯排版字符后仍不同 → 内容改动
    strip = str.maketrans("", "", "".join(patch_protocol.LAYOUT_ONLY))
    return "layout" if p.quote.translate(strip) == p.new_text.translate(strip) else "content"


def to_dicts(patches: list[patch_protocol.Patch], text: str) -> list[dict]:
    out = []
    for p in patches:
        out.append({
            "id": p.id,
            "quote": p.quote,
            "new_text": p.new_text,
            "why": p.why,
            "category": p.category,
            "needs_user_confirm": p.needs_user_confirm,
            "keywords": list(getattr(p, "keywords", []) or []),
            "needs_fill": needs_fill(p),
            "issues": patch_protocol.fact_issues(p, text),
        })
    return out


def needs_fill(p: patch_protocol.Patch) -> bool:
    return patch_protocol.PLACEHOLDER_RE.search(p.new_text) is not None


def pending_fills(patches: list[patch_protocol.Patch]) -> list[str]:
    """还没填的占位符原文（去重，保持出现顺序）。下载前要能一眼看到还差什么。"""
    seen: list[str] = []
    for p in patches:
        for m in patch_protocol.PLACEHOLDER_RE.findall(p.new_text):
            if m not in seen:
                seen.append(m)
    return seen


def checklist(doc: dict | None, gaps: list[str]) -> list[dict]:
    """无 Key 模式的交付物：不改句子，只给"缺什么 + 先改哪三处"。"""
    items: list[dict] = []
    if gaps:
        items.append({
            "kind": "keywords",
            "title": "JD 里有、简历里没有的词",
            "detail": "、".join(gaps[:10]),
            "fix": "只补你真做过的：在对应经历里把动作和结果写清楚，别把词硬塞进技能栏。",
        })
    for it in (doc or {}).get("issues") or []:
        if not isinstance(it, dict):
            continue
        where = (it.get("where") or "").strip()
        problem = (it.get("problem") or it.get("issue") or "").strip()
        fix = (it.get("fix") or "").strip()
        if not problem:
            continue
        items.append({
            "kind": "issue",
            "title": (f"{where}：{problem}" if where else problem)[:80],
            "detail": (it.get("evidence") or "").strip()[:120],
            "fix": fix,
        })
        if len(items) >= 6:
            break
    return items
