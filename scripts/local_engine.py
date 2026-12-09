"""本地规则评测引擎：完全不调用模型。

为什么需要它
------------
这个站点要让别人用，但不能让别人的评审花我的钱，也不能强迫别人先去申请 key。
所以留一条"什么都能用"的路：纯规则，零成本，2 秒出结果。

它查的都是**纯文本就能机械判定**的东西：
格式可解析性（章节/联系方式/乱码/页数）、弱动词、量化缺失、长句、
结构齐全度、JD 关键词覆盖、自评词、隐私回显、结果被埋。

三条写死的边界（不是没做完，是故意的）
------------------------------------
1. **不生成改写句子。** 句子需要语言能力，规则拼出来的中文像机翻，比不改更糟。
   改写只在"大模型模式"提供。这里只给"该改哪一行、补什么事实"的脚手架，
   每条改写都带占位符并且标 needs_user_confirm=true。
2. **不假装看见排版。** 纯文本输入下 visual_level.known=False，
   格式结论只覆盖文本层，报告里明说"排版需对照原文件"。
3. **不打分猜运气。** 分数是五个维度的规则加权，不是"模型觉得"，
   one_line_summary 必须写明这是规则评测。

输出必须通过 check_output + quality_gate 两套校验——不是为了"看起来正规"，
而是这样它才能和历史记录、改版对比、导出 docx 这些功能共用同一条管线。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_output as co  # noqa: E402

SCHEMA_VERSION = "v1.8"
ENGINE = "local-rules"

# 章节根词：和 check_output.SECTION_ROOTS 保持一致，避免"报告说缺、原文有"的官司
ROOTS = co.SECTION_ROOTS

# 数字口径词：出现这些说明至少交代了一半分子分母
DENOM_WORDS = ("相比", "较", "从", "到", "共", "其中", "覆盖", "样本", "用户",
               "接口", "页面", "条", "次", "人", "万", "名", "个")

# 可验证的公开信号（只数类别，不评价学校层次——那属于背景歧视）
COMPETE_SIGNALS = {
    "获奖/竞赛": ("获奖", "奖", "竞赛", "大赛", "冠军", "亚军", "一等奖", "二等奖", "三等奖"),
    "开源/GitHub": ("github", "开源", "gitee"),
    "论文/专利": ("论文", "专利", "发表", "SCI", "EI"),
    "证书": ("证书", "认证", "CET", "雅思", "托福"),
}

# 只用于"建议删除"，绝不用于评价人（check_output 规则 7）
PRIVACY_WORDS = ("年龄", "性别", "婚育", "婚姻", "政治面貌", "民族", "籍贯", "身份证", "身高", "体重")

# 这些行是"身份信息/技能清单/转录说明"，不是经历，不该参与"量化率"统计
_SKIP_BULLET = re.compile(
    r"大学|学院|本科|硕士|博士|高中|GPA|专业排名|专业：|求职意向|手机|邮箱|电话|技能|证书"
    r"|主修课程|核心课程|课程：|转录说明|人工转写|字符识别|OCR|脱敏|原件核对|识别误差"
)
_CLAUSE = re.compile(r"[，,。；;、\n]")


def _is_contact(line: str) -> bool:
    return bool(co.PHONE_RE.search(line) or co.EMAIL_RE.search(line)
                or re.search(r"手机|电话|邮箱", line))


# ---------------------------------------------------------------- 文本切分
def _lines(text: str) -> list[str]:
    return [ln.strip() for ln in (text or "").splitlines() if ln.strip()]


def _body(line: str) -> str:
    return co.strip_bullet(line)


def _bullets(text: str) -> list[str]:
    """像经历条目的行：剥掉标签后还有 10 个字以上，且不是身份/技能信息。"""
    return [ln for ln in _lines(text)
            if len(co.canon(_body(ln))) >= 10 and not _SKIP_BULLET.search(ln)]


def _found_roots(text: str) -> list[str]:
    rc = co.canon(text)
    return [r for r in ROOTS if r in rc]


def _missing_roots(text: str) -> list[str]:
    found = _found_roots(text)
    return [r for r in ROOTS if r not in found]


def _pct_numbers(text: str) -> list[tuple[str, str]]:
    """(百分比数字, 所在行) —— 顺序稳定，方便覆盖审计。"""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for ln in _lines(text):
        for n in sorted(co.numbers_in(ln)):
            if n.endswith("%") and n not in seen:
                seen.add(n)
                out.append((n, ln))
    return out


def _clause_of(line: str, num: str) -> str:
    """数字所在的那一小句——分母经常写在别的句子里，不能拿来冒充口径。"""
    for clause in _CLAUSE.split(line):
        if num and num in clause:
            return clause
    return line


def _has_denominator(line: str, num: str = "") -> bool:
    target = _clause_of(line, num) if num else line
    return any(w in target for w in DENOM_WORDS)


def _flat(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _clip(line: str, n: int = 60) -> str:
    return line if len(line) <= n else line[:n] + "…"


def _longest_line(lines: list[str], min_len: int = 0) -> str:
    """挑一条最长的行当证据锚点；太短的（人名、日期）和联系方式都不算证据。"""
    need = min_len or co.MIN_QUOTE
    best = ""
    for ln in lines:
        if _is_contact(ln):
            continue                      # 引用里回显完整电话/邮箱会被校验器判违规
        if len(co.canon(ln)) > len(co.canon(best)):
            best = ln
    return best if len(co.canon(best)) >= need else ""


# ---------------------------------------------------------------- 五维打分
def _role_fit(text: str, job: str) -> tuple[int, str]:
    rc = co.canon(text)
    terms = [t for t in re.split(r"[\s/、，,·\-|()（）]+", job or "") if len(co.canon(t)) >= 2]
    if not terms:
        return 3, "未提供岗位，按通用标准给中间分（不猜岗位匹配度）"
    hit = sum(1 for t in terms if co.in_text(t, rc))
    rate = hit / len(terms)
    score = 4 if rate >= 0.5 else 3 if rate >= 0.3 else 2 if rate >= 0.15 else 1
    return score, f"岗位关键词命中 {hit}/{len(terms)} 个（{'、'.join(terms[:4])}…）"


def _impact(bullets: list[str]) -> tuple[int, str]:
    if not bullets:
        return 0, "没有可识别的经历条目"
    quant = [b for b in bullets if co.RESULT_SIGNAL.search(b)]
    rate = len(quant) / len(bullets)
    score = 4 if rate >= 0.6 else 3 if rate >= 0.35 else 2 if rate >= 0.15 else 1 if rate > 0 else 0
    return score, f"{len(bullets)} 条经历里 {len(quant)} 条带结果信号（{rate:.0%}）"


def _evidence_quality(text: str, weak: list[str], lines: list[str]) -> tuple[int, str]:
    ratio = len(weak) / max(1, len(lines))
    score = 4 if not weak else 3 if ratio <= 0.2 else 2 if ratio <= 0.4 else 1
    vague_pct = sum(1 for n, ln in _pct_numbers(text) if not _has_denominator(ln, n))
    if vague_pct and score > 1:
        score -= 1
    return max(0, score), f"弱动词行 {len(weak)} 条；{vague_pct} 个百分比没交代口径"


def _structure(text: str, longs: list[str]) -> tuple[int, str]:
    found, missing = _found_roots(text), _missing_roots(text)
    score = 4 if not missing else 3 if len(missing) <= 1 else 2 if len(missing) <= 2 else 1
    # 长句只在"占比够高"时扣分：中文 bullet 60~70 字很常见，
    # 单看条数会把好简历也打成结构差（实测 04 号因此从 69 掉到 56）
    lines = _lines(text)
    if longs and len(longs) >= 6 and len(longs) / max(1, len(lines)) >= 0.4 and score > 0:
        score -= 1
    return max(0, score), f"识别到 {len(found)} 类章节，缺 {len(missing)} 类；{len(longs)} 行长句"


def _competitiveness(text: str) -> tuple[int, str]:
    low = text.lower()
    hits = [name for name, words in COMPETE_SIGNALS.items() if any(w.lower() in low for w in words)]
    score = 4 if len(hits) >= 3 else 3 if len(hits) == 2 else 2 if hits else 1
    return score, "可验证的公开信号：" + ("、".join(hits) if hits else "一条都没看到")


def _score_dims(text: str, job: str, industry: str = "") -> tuple[dict, dict]:
    lines = _lines(text)
    bullets = _bullets(text)
    weak = [ln for ln in lines if co.is_weak_verb_line(ln)]
    longs = [ln for ln in lines if len(co.canon(ln)) >= co.LONG_SENTENCE_MIN]

    parts = {
        "role_fit": _role_fit(text, job),
        "impact": _impact(bullets),
        "evidence_quality": _evidence_quality(text, weak, lines),
        "structure": _structure(text, longs),
        "competitiveness": _competitiveness(text),
    }
    dims = {k: {"score": v[0], "comment": v[1]} for k, v in parts.items()}
    overall = round(sum(dims[k]["score"] * w for k, w in co.weights_of({"industry": industry}).items()) * 20)
    ctx = {"lines": lines, "bullets": bullets, "weak": weak, "longs": longs}
    return dims, {"overall": overall, **ctx}


# ---------------------------------------------------------------- 各部分构造
def _format_review(text: str) -> dict:
    found = _found_roots(text)
    missing = _missing_roots(text)
    flat = _flat(text)
    contact = bool(re.search(r"手机|电话|邮箱|e-?mail", flat, re.I)
                   or re.search(r"1[3-9]\d{9}", flat))
    garbled = len(co.GARBLED_RE.findall(text))
    pages = max(1, round(len(co.canon(text)) / co.PAGES_CHARS))

    findings: list[str] = []
    if missing:
        findings.append(
            "缺 " + "、".join(missing) + " 类章节：学生简历常见，不影响机器解析，"
            "但 HR 会先找这几段，缺了要在别处补上对应证据"
        )
    if garbled >= 50:
        findings.append(f"检测到 {garbled} 个乱码/私用区字符，机器读出来的可能是乱码")
    if not contact:
        findings.append("文本里找不到手机号或邮箱，ATS 与 HR 都无法联系你")
    if not findings:
        findings.append("文本层没发现结构性问题")

    if garbled >= 50 or not contact or len(missing) >= 3:
        verdict, risk = "blocking", "high"
    elif missing:
        verdict, risk = "risky", "medium"
    else:
        verdict, risk = "clean", "low"

    return {
        "verdict": verdict,
        "text_level": {
            "sections_found": found,
            "sections_missing": missing,
            "contact_parseable": contact,
            "garbled_char_count": min(garbled, 500),
            "estimated_pages": pages,
            "risk": risk,
            "findings": findings,
        },
        "visual_level": {
            "known": False,
            "checks": [],
            "density": "unknown",
        },
        "summary": (
            "只查了文本层（章节/联系方式/乱码/页数估算）：" + "；".join(findings)[:150]
            + "。排版需你自己对照原文件，规则引擎看不到版面"
        ),
    }


_JD_STOP = {
    "岗位职责", "工作职责", "职位描述", "岗位描述", "任职要求", "职位要求", "岗位要求",
    "我们希望", "希望你", "加分项", "福利待遇", "薪资范围", "工作地点", "联系方式",
    "岗位", "职责", "要求", "描述", "优先", "以上", "以下", "其他", "相关",
}

_LEAD_VERBS = (
    "负责", "参与", "协助", "推动", "搭建", "制定", "完成", "独立", "主导", "跟进",
    "维护", "熟悉", "熟练", "掌握", "具备", "了解", "精通", "能够", "可以", "具有",
    "拥有", "要求", "需要", "优先考虑", "优先", "能", "有", "包含", "包括", "涵盖",
    "推进", "落地",
)

_INNER_VERBS = (
    "负责", "制定", "搭建", "提升", "优化", "推动", "跟进", "维护", "参与", "协助",
    "主导", "完成", "实现", "建立", "设计", "管理", "使用", "支持", "驱动", "分析",
)

_TAIL_PARTICLES = re.compile(r"(?:以及|并且|并对|并为|并能|并|且|对|为|在|能|可|的|等|者)+$")

_VERB_WORDS = set(_LEAD_VERBS) | set(_INNER_VERBS)


def _jd_term(clause: str) -> str:
    """把 JD 的一段话削成一个像关键词的词组：去掉开头动词、结尾连词、并列虚词。"""
    t = clause.strip(" -•·，,。.、：:与和及或")
    for _ in range(6):
        before = t
        for v in _LEAD_VERBS:
            if t.startswith(v) and len(t) > len(v):
                t = t[len(v):].strip("：: 的")
        for v in _INNER_VERBS:
            if t.startswith(v) and len(t) > len(v):
                t = t[len(v):].strip("：: 的")
                continue
            i = t.find(v, 1)
            if 0 < i < len(t) - 2:
                t = t[i + len(v):].strip("：: 的")
                break
        t = _TAIL_PARTICLES.sub("", t).strip(" -•·，,。.、：:与和及或")
        if t == before:
            break
    return t


def _jd_terms(jd: str) -> list[str]:
    """从 JD 抽关键词。按标点切句，再按并列词拆，最后削掉动词与虚词。

    中文 JD 的整句（"负责会员体系与用户增长"）不是关键词；直接拿整句去比对，
    覆盖率会被算成 0%，用户看到的是"❌ 岗位职责：简历里完全没有"这种废提示。
    """
    out: list[str] = []
    seen: set[str] = set()
    stop = {co.canon(s) for s in _JD_STOP}
    for clause in re.split(r"[。；;，,、\n\r/|（）()\s:：]+", jd):
        if not clause.strip():
            continue
        parts = re.split(r"[与和及或]", clause) if len(clause) > 6 else [clause]
        for part in parts:
            term = _jd_term(part)
            key = co.canon(term)
            if not (2 <= len(key) <= 8):
                continue
            if key in stop or key in seen:
                continue
            if key in {co.canon(v) for v in _VERB_WORDS}:
                continue
            seen.add(key)
            out.append(term)
        if len(out) >= 12:
            break
    return out[:10]


def _jd_match(text: str, jd: str) -> dict:
    rc = co.canon(text)
    if not (jd or "").strip():
        return {
            "jd_provided": False,
            "keywords": [],
            "coverage_rate": None,
            "stuffed_terms": [],
            "irrelevant_note": "没有提供 JD，只能按岗位名和通用标准看",
            "gap_summary": "贴上目标岗位的 JD 可以算出关键词覆盖率（大模型模式还能判断是否生硬堆砌）",
        }

    terms = _jd_terms(jd)

    keywords = []
    for t in terms:
        present = co.in_text(t, rc)
        keywords.append({
            "term": t,
            "in_resume": present,
            "natural": present,          # 命中就算自然：规则引擎判不了"堆砌"
            "where": "简历原文命中" if present else "",
        })
    if not keywords:
        return {
            "jd_provided": False,
            "keywords": [],
            "coverage_rate": None,
            "stuffed_terms": [],
            "irrelevant_note": "JD 写得太短，抽不出可比对的关键词",
            "gap_summary": "把 JD 里「岗位职责/任职要求」整段贴进来，才能算覆盖率",
        }
    natural = sum(1 for k in keywords if k["natural"])
    gaps = [k["term"] for k in keywords if not k["natural"]]
    return {
        "jd_provided": True,
        "keywords": keywords,
        "coverage_rate": round(natural / len(keywords), 2),
        "stuffed_terms": [],
        "irrelevant_note": "只做字符串级覆盖判断，不判断表达是否生硬",
        "gap_summary": ("JD 里这些词简历没有对应内容：" + "、".join(gaps[:6])) if gaps else "JD 关键词都覆盖到了",
    }


def _issues(text: str, ctx: dict) -> list[dict]:
    """每条都必须能回指原文，且 fix 带可执行锚点（check_output 会验）。"""
    issues: list[dict] = []
    weak: list[str] = ctx["weak"]
    longs: list[str] = ctx["longs"]

    for line in weak[:2]:
        verb = next((v for v in co.VERB_WEAK if _body(line).startswith(v)), "参与")
        issues.append({
            "id": f"I{len(issues) + 1}",
            "dimension": "impact",
            "severity": "high" if not issues else "medium",
            "issue": f"这一行以弱动词「{verb}」开头，读起来像在旁听而不是在负责",
            "evidence": line,
            "why": "面试官看的是你独立做了什么、带来了什么结果；"
                   "「参与/协助」这类动词把自己写成了旁观者，也天然接不上结果",
            "fix": f"把「{_clip(line, 18)}」里开头的「{verb}」提到句首，换成你实际承担的动作，"
                   "句末再接上能核对的结果（覆盖了几个模块、耗时变了多少都算）",
            "assertion": "fact",
        })

    for line in longs[:2]:
        snippet = _body(line)[:14]
        issues.append({
            "id": f"I{len(issues) + 1}",
            "dimension": "structure",
            "severity": "medium",
            "issue": "这一行太长，一眼扫不到重点",
            "evidence": line,
            "why": "初筛是扫读，一句话塞三件事，读者会跳过去后面那半句",
            "fix": f"在「{snippet}」这一句里断成两句，把结果提到前半句："
                   f"「{snippet}」→ 先说做了什么，再单独一句写结果",
            "assertion": "fact",
        })

    for line in _lines(text):
        for word in PRIVACY_WORDS:
            if word in line:
                issues.append({
                    "id": f"I{len(issues) + 1}",
                    "dimension": "structure",
                    "severity": "low",
                    "issue": f"简历里写了「{word}」这类与岗位无关的个人信息",
                    "evidence": line,
                    "why": "这类信息不参与判断，写上去只是占地方；"
                           "写错一处还会在面试里被追问，不如不写",
                    "fix": f"删掉「{word}」这一项，把腾出的空间留给你做的事",
                    "assertion": "fact",
                })
                break
        if len(issues) >= 6:
            break

    for num, line in _pct_numbers(text)[:1]:
        if _has_denominator(line, num):
            continue
        issues.append({
            "id": f"I{len(issues) + 1}",
            "dimension": "evidence_quality",
            "severity": "high",
            "issue": "这个百分比没有交代分子分母，面试官一定会问",
            "evidence": line,
            "why": "只写结论不写口径，对方只能反复追问；说不清来源的数字反而扣分",
            "fix": "在数字后面补一句口径：把「就算出来的比例」改成"
                   "「统计范围 + 分子 / 分母」，比如「X 个样本里 Y 个超期」",
            "assertion": "fact",
        })

    if len(_missing_roots(text)) >= 2:
        missing = _missing_roots(text)
        # fix 里必须带一段引用的原文：门禁要求「建议能落到引用到的那一行上」，
        # 只说「新增一个章节」会被判成不可执行（ISSUE_FIX_NOT_ACTIONABLE）撤下，
        # 于是整份简历一条问题都不剩 → 用户看到「未通过事实与结构校验」。线上真撞过。
        anchor_line = _longest_line(_lines(text))
        anchor_snippet = _clip(_body(anchor_line), 12)
        issues.append({
            "id": f"I{len(issues) + 1}",
            "dimension": "structure",
            "severity": "medium",
            "issue": "简历缺少 " + "、".join(missing) + " 类章节",
            "evidence": anchor_line,
            "why": "HR 会按固定顺序找经历，找不到就直接跳到下一份",
            "fix": f"把「{anchor_snippet}」这条现有的做事记录挪进「{missing[0]}」小节"
                   f"（背景一句、你做的两句、结果一句），或另起「{missing[0]}」小节补同类证据",
            "assertion": "fact",
        })

    # 缺实习/缺作品链接是实习简历最常见的两条硬伤，且一定能找到真行做证据
    if "实习" not in _found_roots(text):
        anchor = _longest_line(ctx["bullets"])
        if anchor:
            issues.append({
                "id": f"I{len(issues) + 1}",
                "dimension": "role_fit",
                "severity": "high",
                "issue": "简历里没有实习经历段落，而投的是实习岗",
                "evidence": anchor,
                "why": "实习岗筛的就是「有没有在真实项目里交付过」；"
                       "只有课程项目时，别人默认你还需要带教",
                "fix": f"把「{_clip(anchor, 14)}」这类课程/竞赛项目改写成有交付、有协作、有上线痕迹的表述，"
                       "并补上项目持续了多久、做到哪一步算完成",
                "assertion": "fact",
            })

    low_text = text.lower()
    if not any(k in low_text for k in ("github", "gitee", "作品集", "个人网站", "http")):
        anchor = _longest_line([ln for ln in _lines(text) if "技能" in ln or "工具" in ln]
                               or ctx["bullets"])
        if anchor:
            issues.append({
                "id": f"I{len(issues) + 1}",
                "dimension": "competitiveness",
                "severity": "medium",
                "issue": "没有可点开的代码仓库或作品链接",
                "evidence": anchor,
                "why": "面试官想先看一眼你写的东西再决定聊不聊；没有链接就只能靠简历措辞说服他",
                "fix": f"在页首补一行仓库地址，把「{_clip(anchor, 14)}」所在项目里能公开的部分整理成 README",
                "assertion": "fact",
            })

    if not issues:
        anchor = _longest_line(ctx["bullets"] or _lines(text))
        if anchor:
            issues.append({
                "id": "I1",
                "dimension": "impact",
                "severity": "low",
                "issue": "文本层没查到硬问题，但经历里的成果还可以写得更具体",
                "evidence": anchor,
                "why": "规则引擎只能查出机械问题；写得够不够好需要语义判断，那部分要模型来看",
                "fix": f"给「{_clip(anchor, 14)}」这类条目逐条补上能核对的数字：覆盖了多少、花了多久、结果动了多少",
                "assertion": "fact",
            })

    # 证据短的（人名、日期行）换成能引用的行，避免「引用不在原文」
    fixed: list[dict] = []
    for it in issues:
        if len(co.canon(it["evidence"])) < co.MIN_QUOTE:
            alt = _longest_line(_lines(text))
            if not alt:
                continue
            it = dict(it, evidence=alt)
        fixed.append(it)
    return fixed[:6]


# ---------------------------------------------------------------- 改写建议
# 旧版给的是「原句，[待补充：处理量、耗时或效果幅度]」——半截句子加方括号占位：
# 既不能直接粘回简历，也没告诉本人缺的到底是规模、口径还是结果。
# 新版把两件事拆开：
#   · rewritten 只用简历里**已经写着的字**重排（语序 / 断句 / 标题行里已有的项目名），
#     必须是能直接粘的完整句子：不新增数字、不换动词、不留占位符；
#   · 缺的事实全部转成 questions，交给本人回答。引擎绝不替用户编事实。
# 三条硬约束（对应 check_output / quality_gate 的守卫）：
#   ① rewritten 里的数字必须都出自原文，否则整条被撤下；
#   ② rewritten 不能比原句用更强的动词，否则被判成 ownership_upgrade（那是改事实，不是措辞）；
#   ③ 凡是真动了字、或把句子归到某个名下的，都要本人确认过才能进「可直接复制」区。
_CLAUSE_SPLIT = re.compile(r"[，,；;]")
# 口语化的「了」：只删紧跟在动词后面的那个，避免误伤「了解」这类字本身
# 「了/过」都是口语时态词，删掉不改变事实；只认紧跟在动词后面的那个，避免动到「了解」这类词本身
_CLAUSE_HAS_LE = re.compile(r"(参与|完成|使用|实现|编写|修复|设计|搭建|优化|推动|负责|接手|做|用|写|跑|搭)(?:了|过)")
# 句首弱动词后面若还有这些动词开头的分句，说明"具体动作"本来就写在句子里
_LEAD_STRONG = tuple(co.VERB_MID) + tuple(co.VERB_STRONG)
# 「把 X 从 A 降到 B」里的「把」是口语虚词；只有后面确实跟着数字变化时才敢删，
# 否则「把缓存做在前面」这类句子删了「把」就不成句，宁可不动。
_TIGHTEN_HEAD = re.compile(r"^(?:把|将)(?=.{2,}?)(.*)$")
_RESULT_CHANGE = re.compile(
    r"从.{1,24}?到|\d[^，,；;]{0,8}?(?:降到|降至|提升到|提升至|降低到|降低|缩短到|压缩到|增加到)")
# 只有标题里带这些词才适合当范围标签；公司/实习标题不搬（「某科技公司：负责…」不像简历句子）
_PROJECT_WORD = re.compile(r"项目|平台|系统|小程序|网站|课程设计|课题|作品|工具库|引擎|机器人|客户端")
# 标题行形如「2024.06-2024.12 焕彩印切 主要成员」：先剥开头日期，再剥结尾日期和角色后缀
_TITLE_LEAD_DATE = re.compile(
    r"^\s*\d{4}\s*[.\-/年]\s*[^\s~至]*\s*(?:[-~至]\s*\d{4}\s*[.\-/年]\s*[^\s~至]*)?\s*")
_TITLE_TAIL_DATE = re.compile(r"\s*\d{4}\s*[.\-/年].*$")
_TITLE_ROLE_TAIL = re.compile(
    r"\s*(?:项目成员|团队成员|核心成员|主要成员|成员|负责人|队长|组长|组员|队员"
    r"|独立开发|独立设计开发|个人项目)\s*$")
_URL = re.compile(r"https?://\S+")
_YEAR = re.compile(r"\d{4}\s*[.\-/年]")
# 「项目概述：」「主要职责：」是结构性小标题，留在句子里只会把句子顶住
# 条目行只认真正的项目符号；标题行也可能带「课程项目：」这种冒号标签，
# 用 strip_bullet 前后不等来判断条目会误伤标题（标题被跳过 → 找不到项目名）。
_BULLET_START = re.compile(r"^[•·\-\*●◦▪]")
_SCAFFOLD_HEAD = re.compile(
    r"^(?:项目概述|概述|项目背景|背景|项目简介|项目描述|简介|主要职责|工作职责|项目职责"
    r"|职责|工作内容|主要工作|个人贡献|项目流程)\s*[:：]")
# 技术栈/技能这类行本身不是成就，改写成句子没有意义，整行跳过
_SKIP_LINE_HEAD = re.compile(r"^(?:技术栈|技术选型|开发环境|环境|技能|工具链)\s*[:：]")


# 一句长句断成两句时，两边都至少要有 8 个字（canon 后）。按逗号切、按结果句切都
# 卡这条线：切出来的某一半短于 8 字，基本就是「…日常运营，搭建」这种半截话
# （v2.7.7 评测里第 1 条残句就是这么来的）。切不出合格的两半，这一行干脆不产改写。
_MIN_SPLIT_CHARS = 8


def _split_ok(left: str, right: str) -> bool:
    """切开后的两半是不是都够长、都还站得住（两边都不能是残句）。"""
    return (len(co.canon(left)) >= _MIN_SPLIT_CHARS
            and len(co.canon(right)) >= _MIN_SPLIT_CHARS)


def _split_clauses(body: str) -> list[str]:
    """按逗号/分号切分句（不切顿号：技能清单里的「Java、Go」得算一块）。"""
    return [c.strip() for c in _CLAUSE_SPLIT.split(body) if c.strip()]


def _head_of(line: str) -> tuple[str, str, bool]:
    """返回 (保留的前缀, 正文, 是否剥掉了结构性小标题)。

    为什么要单独处理前缀：strip_bullet 会把【竞品分析与需求定义】这类分组标签一起剥掉，
    改写时只输出正文，用户自己的标签就凭空没了——那是丢信息，不是改写。
    但「项目概述：」「主要职责：」只是结构占位，留在句子里反而把句子顶住，见 _SCAFFOLD_HEAD。
    """
    full = re.sub(r"^[•·\-\*\s　]+", "", line or "").strip()
    core = _body(line)
    head = ""
    if core and len(full) > len(core) and full.endswith(core):
        head = full[: len(full) - len(core)]
    if head and _SCAFFOLD_HEAD.match(head):
        return "", core, True          # 剥掉的是脚手架，句子本身算真改了字
    return head, core, False


def _project_label(lines: list[str], line: str) -> str:
    """这条上方最近的项目标题（去掉日期、角色和链接），没有就返回空串。

    为什么需要：单看「使用 Spring Boot 搭建了服务端」没有主语，粘出去读者对不上是哪个项目；
    项目名本来就写在简历的标题行里，把它挪成范围只是把已有信息说出来，不算编造。
    """
    try:
        i = lines.index(line)
    except ValueError:
        return ""
    for prev in reversed(lines[:i]):
        if _BULLET_START.match(prev.strip()):   # 还在上一条经历的条目区，继续往上找标题
            continue
        if _is_contact(prev):
            return ""
        if len(co.canon(prev)) <= 6 and any(r in prev for r in ROOTS):
            return ""                       # 「项目经历」「教育背景」是章节名，不是项目名
        if not _PROJECT_WORD.search(prev):
            return ""
        label = _URL.sub(" ", prev)
        label = _TITLE_TAIL_DATE.sub("", _TITLE_LEAD_DATE.sub("", label))
        label = _TITLE_ROLE_TAIL.sub("", label)
        segs = [s.strip(" 　:：,，") for s in re.split(r"[|｜]", label)]
        segs = [s for s in segs if s]
        label = (max(segs, key=len) if segs else "").split("：")[-1].strip(" 　:：,，")
        return label if 2 <= len(label) <= 40 else ""
    return ""


def _tighten(clause: str) -> str:
    """删掉句首的「把/将」，但只在后半句是「从 A 到 B」这种数字变化时才删。"""
    m = _TIGHTEN_HEAD.match(clause or "")
    if not m:
        return clause
    rest = m.group(1)
    return rest.strip() if _RESULT_CHANGE.search(rest) else clause


def _polish(text: str) -> str:
    """顺手去掉口语时态词（做了→做），只动虚词，不动动词本身。"""
    return _CLAUSE_HAS_LE.sub(r"\1", text)


def _rewrite_options(head: str, body: str, label: str,
                     force_real: bool = False) -> list[tuple[int, bool, str, str, bool]]:
    """同一句话的几种诚实改法：(优先级, 是否真改了字, 句子, 为什么, 要不要本人确认)。

    「是否真改了字」看 canon 变不变：check_output 把只动标点的改写记成「与原句相同」
    的 warning（会占掉报告顶部问题位），所以真改了字的一定排前面。
    每一条都只动语序/虚词，不换动词、不加数字 —— 这两种动的是事实，不是措辞。
    """
    cl = _split_clauses(body)
    tight = [_tighten(c) for c in cl]        # 去掉「把/将」这类口语虚词后的分句
    tightened = tight != cl
    # 句子内部已经有「小标题：」时改用竖线分隔，否则会出现「项目：小标题：正文」两层冒号
    inner_label = bool(head) or bool(re.match(r"^[^：:，,]{1,20}[：:]", body))
    glue = "｜" if inner_label else "："
    opts: list[tuple[int, bool, str, str, bool]] = []

    # 1. 句首弱动词：把同一句里已经写着的具体动作挪到最前面。
    #    动词一个字都不改（「参与」仍留在句子里），事实强度没变，不用本人再确认。
    if len(tight) >= 2 and tight[0][:2] in co.VERB_WEAK:
        for j in range(1, len(tight)):
            c = tight[j]
            if c[:2] in _LEAD_STRONG and not co.RESULT_SIGNAL.search(c):
                rest = tight[:j] + tight[j + 1:]
                opts.append((0, True, head + "，".join([c] + rest) + "。",
                             f"句首的「{tight[0][:2]}」把自己写成了旁观者，而具体动作「{c}」"
                             "本就写在同一句里；提到最前面即可 —— 动词照抄，没有升级任何事实",
                             False))
                break

    # 2. 去掉「把」并把结果分句独立出来：「把 X 从 A 降到 B」→「X 从 A 降到 B。」
    #    简历里「把」是口语虚词，删掉不改变任何事实，句子反而更像书面陈述。
    if tightened:
        if co.RESULT_SIGNAL.search(body) and len(tight) >= 2:
            res_i = next((i for i, c in enumerate(tight)
                          if i > 0 and co.RESULT_SIGNAL.search(c)), 0)
            left, right = "，".join(tight[:res_i]), "，".join(tight[res_i:])
            if _split_ok(left, right):
                opts.append((1, True,
                             head + left + "。" + right + "。",
                             "「把 X 从 A 降到 B」是聊天口气；去掉「把」，结果单独成句，"
                             "事实一个字没改，扫读时一眼落在数字上", False))
        opts.append((2, True, head + "，".join(tight) + "。",
                     "去掉口语化的「把/将」，句子更紧凑；动作、数字都照抄原文", False))

    # 3. 补范围：把标题行里的项目名搬进来（归到哪个项目是推断，让本人点一次头）
    if label and label != body:
        opts.append((3, True, f"{label}{glue}{head}{_polish(body)}。",
                     f"这句话单看不知道属于哪个项目；把简历上已经写着的标题「{label}」"
                     "挪成范围，正文一个字没动", True))

    # 4. 去掉口语化的「了」：简历里「完成需求梳理」比「完成了需求梳理」更紧
    if _CLAUSE_HAS_LE.search(body):
        opts.append((4, True, head + _CLAUSE_HAS_LE.sub(r"\1", body) + "。",
                     "「完成了/参与了」是聊天口气；简历写动作时不带「了」，句子更紧、也更好扫读",
                     False))

    # 5. 结果单独成句：初筛是扫读，结果和动作挤在一行会被跳过去（只动标点，排在后面）
    #    切点只认「两边都够长」的那种；切出来一边是半截，就不给这个改法。
    res = next((i for i, c in enumerate(cl) if i > 0 and co.RESULT_SIGNAL.search(c)), None)
    if res is not None and _split_ok("，".join(cl[:res]), "，".join(cl[res:])):
        opts.append((5, force_real,
                     head + "，".join(cl[:res]) + "。" + "，".join(cl[res:]) + "。",
                     "把结果分句单独成句，扫读第一眼就落在结果上；字一个没改，只改了断句",
                     False))

    # 6. 长句断成两句：一句话里塞了两件事，谁也压不住谁（只动标点，排在后面）
    if res is None and len(cl) >= 2 and _split_ok(cl[0], "，".join(cl[1:])):
        opts.append((6, force_real, head + cl[0] + "。" + "，".join(cl[1:]) + "。",
                     "一句话里塞了两件事，断成两句，各说一件事；字一个没改", False))

    # 7. 兜底：原文本来就是完整句，只能补句号 —— 缺的事实全交给下面的追问
    if not opts:
        opts.append((7, force_real, head + body + "。",
                     "原句已经是完整句，只补了句号；缺的事实都在下面的追问里", False))
    # 最后一道闸：切点不好、读不通的改法一条都不返回。宁可这一行不给改写，
    # 也不给一条「看着像句子、其实半截」的东西（评测第 2 条要的就是这个）。
    return [o for o in opts if co.rewrite_is_complete(o[2])[0]]


def _questions(line: str, body: str, section: str) -> list[str]:
    """这条改写缺哪些事实，就按简历场景问哪些（每条以「？」收尾，最多 3 条）。

    为什么单独成字段、不揉进句子：句子要能直接粘回简历，问题要能拿去问本人。
    混在一句里，句子就不再是能交出去的句子；分开以后报告可以直接列成问答清单。
    """
    qs: list[str] = []

    def add(q: str) -> None:
        if q.endswith("？") and q not in qs:
            qs.append(q)

    if section == "求职意向":
        add("可到岗时间和每周能到岗几天，能写进这一行吗？")
    if section == "技能":
        add("这些技能里，哪一个你能当场写出代码或讲清底层原理？")
    if not co.RESULT_SIGNAL.search(body):
        add("这件事最后的结果是什么，有验收、上线或使用数据能对上吗？")
    nums = sorted(co.numbers_in(body))
    if not nums:
        add("这句里没有能核对的数字，规模、耗时、效果幅度，你能补上哪一个？")
    for n in nums[:1]:
        if n.endswith("%") and not _has_denominator(body, n):
            add(f"「{n}」是按什么口径算的，分子和分母各是多少？")
    if _body(line)[:2] in co.VERB_WEAK:
        add("这件事里哪部分是你独立完成的，哪部分是你配合别人做的？")
    if not re.search(r"个月|天|周|年|学期|持续", body):
        add("这段经历持续了多久，大概占你多少时间？")
    add("如果面试官追问这一条，你能说清自己具体做了哪一步吗？")
    return qs[:3]


def _rewrites(text: str, ctx: dict) -> list[dict]:
    """给出能直接粘回简历的完整句子，并把缺的事实拆成 questions 让本人回答。"""
    lines = _lines(text)
    picked: list[tuple[int, dict]] = []      # 真改了字的（canon 会变）
    fallback: list[tuple[int, dict]] = []    # 只动标点的，只在凑不够两条时顶上
    seen: set[str] = set()

    def consider(line: str, section: str) -> None:
        key = co.canon(line)
        if not key or key in seen or len(key) < co.MIN_QUOTE or _is_contact(line):
            return
        if _YEAR.search(line) and not _CLAUSE_SPLIT.search(line):
            return                           # 标题行/带年份的抬头行不需要改写成句子
        head, body, dropped = _head_of(line)
        if head and _SKIP_LINE_HEAD.match(head):
            return                           # 技术栈/技能清单行不是成就，不硬凑成句子
        body = body.rstrip("。；;，,、 ").strip()
        if not body:
            return
        seen.add(key)
        opts = _rewrite_options(head, body, _project_label(lines, line), dropped)
        if not opts:
            return                           # 这句怎么切都切不出完整句子：宁可少一条改写
        rank, real, sentence, why, confirm = next((o for o in opts if o[1]), opts[0])
        if not co.rewrite_is_complete(sentence)[0]:
            return                           # 双保险：产出的句子再过一遍完整性校验
        item = {
            "section": section,
            "original": line,
            "rewritten": sentence,
            "rationale": why,
            "fact_delta": "wording",
            "needs_user_confirm": confirm,
            "questions": _questions(line, body, section),
        }
        (picked if real else fallback).append((rank, item))

    # 优先看最该改的三类：句首弱动词 → 写了结果的 → 其余条目（长的先断句）
    order = ([b for b in ctx["bullets"] if _body(b)[:2] in co.VERB_WEAK]
             + [b for b in ctx["bullets"] if co.RESULT_SIGNAL.search(b)]
             + sorted(ctx["bullets"], key=lambda b: -len(co.canon(b))))
    for line in order:
        consider(line, "经历")
    if len(picked) + len(fallback) < 2:      # 条目太少时退到意向/技能/基本信息行
        for line in lines:
            if len(co.canon(line)) < co.MIN_QUOTE:
                continue
            if re.search(r"意向|目标|求职", line):
                consider(line, "求职意向")
            elif re.search(r"技能|工具|语言|框架", line):
                consider(line, "技能")
            else:
                consider(line, "基本信息")
            if len(picked) + len(fallback) >= 2:
                break

    # 位次小的排前面；同位次保持简历顺序，保证同一份简历每次结果一致
    picked.sort(key=lambda r: r[0])
    fallback.sort(key=lambda r: r[0])
    out = [it for _, it in picked[:2]]
    for _, it in fallback:
        if len(out) >= 2:
            break
        out.append(it)
    return out


def _number_audit(text: str) -> list[dict]:
    audit = []
    for num, line in _pct_numbers(text)[:3]:
        clear = _has_denominator(line, num)
        audit.append({
            "number": num,
            "context": line[:200],
            "source_clarity": "partial" if clear else "vague",
            "denominator": "原文给出了一部分口径" if clear else "原文没写清分子分母",
            "measured_or_estimated": "unknown",
            "questions": [f"这个 {num} 的分子分母分别是什么？", "是用什么方式统计出来的？"],
            "fix": f"在 {num} 后面补一句口径，写成「{num} 是在什么范围里算出来的」",
        })
    return audit


def _showcase(text: str, ctx: dict, format_review: dict) -> dict:
    found = _found_roots(text)
    if "项目" in found and "实习" not in found:
        positioning = "以项目和课程作业为主的候选人，没有实习经历"
    elif "实习" in found and "项目" in found:
        positioning = "有实习也有项目，但两者之间的主线还不清楚"
    elif "实习" in found:
        positioning = "以实习经历为主的候选人"
    else:
        positioning = "经历线索偏弱，读不出一句话定位"
    has_thread = bool(found) and ("项目" in found or "实习" in found)

    buried = []
    for line in ctx["bullets"]:
        if not co.numbers_in(line):
            continue
        head = line.strip()[:co.HEAD_CHARS]
        if co.RESULT_LABEL.search(head):
            continue
        buried.append({"line": line, "result_position": "结果挤在句子后半段"})
        if len(buried) >= 2:
            break

    self_praise = []
    for word in co.SELF_PRAISE:
        for line in _lines(text):
            if word in line:
                self_praise.append(_clip(line, 40))
                break
    return {
        "positioning": positioning,
        "has_thread": has_thread,
        "weak_verb_lines": ctx["weak"][:8],
        "buried_results": buried,
        "self_praise": self_praise[:8],
        "note": "弱动词/自评词/结果位置都由规则直接扫原文得到，不是模型判断",
    }


def _followup_risks(text: str, ctx: dict) -> list[dict]:
    """每条都要给全四件事：原话、面试官怎么问、怎么准备、答错长什么样。

    只写「面试官可能会问 X」等于把球踢回给用户；prepare/pitfall 才是他能照着做的部分。
    """
    risks = []
    for num, line in _pct_numbers(text)[:2]:
        if _has_denominator(line, num):
            continue
        risks.append({
            "line": line,
            "questions": [f"{num} 是怎么算出来的？", "基线是多少？", "这个指标为什么重要？"],
            "ask": f"这个 {num} 是怎么算出来的？分子分母分别是什么？",
            "prepare": (
                "先报口径（哪个环节、什么条件下、改前改后各是多少），"
                "再给数据来源（压测报告、监控曲线、后台报表选一个），最后才说结论；"
                "分母算不清就把这条数字从简历里删掉。"
            ),
            "pitfall": "答「大概是估的」「记不清了」，或者被问分母时改口说「这个是团队一起做的」。",
            "risk": "high" if not risks else "medium",
        })
    if not risks and ctx["bullets"]:
        risks.append({
            "line": ctx["bullets"][0],
            "questions": ["这段经历里你自己负责的是哪一部分？", "结果是怎么衡量的？"],
            "ask": "这段里哪一部分是你独立负责的？做到什么程度？",
            "prepare": (
                "准备一句能落到动作和产出的话：你负责的模块、你做的判断、换成别人接手会差在哪；"
                "再补一句结果是怎么被看见的（上线时间、谁在用、数据在哪看）。"
            ),
            "pitfall": "全程用「我们」，被问「具体你做了什么」时开始描述团队流程。",
            "risk": "medium",
        })
    keep = [r for r in risks if len(co.canon(r["line"])) >= co.MIN_QUOTE][:3]
    if keep:
        return keep
    # 兜底：整份简历没有一条够长可引用的行时，仍然要给一条可追问的风险
    fallback = _longest_line([ln for ln in _lines(text) if not _is_contact(ln)], min_len=1)
    return [{
        "line": fallback or text.strip()[:200],
        "questions": ["这段经历里你自己负责的是哪一部分？", "结果是怎么衡量的？"],
        "ask": "这段经历里你具体负责哪一部分？",
        "prepare": "列三件只有你知道的事：你改过什么、你拦下过什么、你交接时留下了什么。",
        "pitfall": "只能说出岗位职责，说不出自己做过的一个具体决定。",
        "risk": "medium",
    }]


def _next_actions(dims: dict, format_review: dict, industry: str = "") -> list[dict]:
    """第一条必须是检查器允许的那几种目标之一（硬伤 / 最低分维度 / 格式阻断）。"""
    w = co.weights_of({"industry": industry})
    lowest = min(w, key=lambda k: (dims[k]["score"], -w[k]))
    acts: list[dict] = []
    if format_review["verdict"] == "blocking":
        acts.append({
            "action": "先修格式：让文字能被机器和你自己一眼读出来",
            "targets": "format_review",
            "est_minutes": 10,
            "expected_gain": "verdict_upgrade",
        })
    first_by_dim = {
        "impact": {"action": "挑 2 条经历，把结果补成可核对的数字（没有数字就写清范围）",
                   "targets": "impact", "est_minutes": 20, "expected_gain": "verdict_upgrade"},
        "role_fit": {"action": "把岗位要求里的关键词逐条对上你的经历，缺的在经历里补证据",
                     "targets": "role_fit", "est_minutes": 15, "expected_gain": "verdict_upgrade"},
        "evidence_quality": {"action": "给每个百分比补一句分子分母，说不清就换成能说清的数字",
                             "targets": "evidence_quality", "est_minutes": 15, "expected_gain": "risk_down"},
        "structure": {"action": "把 60 字以上的长句断成两句，结果提到前半句",
                      "targets": "structure", "est_minutes": 10, "expected_gain": "score_up"},
        "competitiveness": {"action": "把获奖/证书/开源作品的名称和年份补全，别只写「多次获奖」",
                            "targets": "competitiveness", "est_minutes": 10, "expected_gain": "score_up"},
    }
    if not acts or acts[0].get("targets") != "format_review":
        acts.insert(0, first_by_dim[lowest])
    for key, item in first_by_dim.items():
        if key != lowest and len(acts) < 3:
            acts.append(item)
    return acts[:3]


def _before_submit(issues: list[dict]) -> list[str]:
    out = ["逐条回答每条改写下面的追问，确认句子里的数字与结果都是你本人做过的"]
    if any(it["dimension"] == "evidence_quality" for it in issues):
        out.append("确认每个数字都能说出分子分母和统计时间")
    out.append("确认联系方式与投递渠道一致，邮箱别写成学校临时邮箱")
    return [x[:80] for x in out[:4]]


def _missing_info(text: str, ctx: dict, jd: dict) -> list[str]:
    out = []
    low = text.lower()
    if "github" not in low and "gitee" not in low:
        out.append("没有代码仓库或作品链接，技术岗会被追问「在哪能看」")
    if not any(co.RESULT_SIGNAL.search(b) for b in ctx["bullets"]):
        out.append("经历里几乎没有可核对的结果数字")
    if not jd.get("jd_provided"):
        out.append("没提供目标岗位 JD，无法算关键词覆盖率")
    if len(_missing_roots(text)) >= 2:
        out.append("缺少 " + "、".join(_missing_roots(text)) + " 类章节")
    return out[:6]


# ---------------------------------------------------------------- 组装
def build(text: str, job: str = "", jd: str = "", image_known: bool = False,
          industry: str = "") -> dict:
    """把一份简历原文变成符合 v1.8 契约的评审结果（全部由规则生成）。"""
    if not (text or "").strip():
        raise ValueError("简历原文为空")

    dims, ctx = _score_dims(text, job, industry)
    overall = ctx["overall"]
    format_review = _format_review(text)
    if image_known:                      # 有截图也不假装能判版面，规则引擎不做视觉
        format_review["summary"] = (
            "规则引擎不做视觉判断，只查了文本层；排版请对照原文件由大模型模式确认"
        )
    issues = _issues(text, ctx)
    rewrites = _rewrites(text, ctx)
    jd_match = _jd_match(text, jd)
    showcase = _showcase(text, ctx, format_review)
    followup = _followup_risks(text, ctx)
    audit = _number_audit(text)
    heads = ctx["bullets"] or _lines(text)

    doc = {
        "schema_version": SCHEMA_VERSION,
        "engine": ENGINE,
        "gate_hr": {"pass": False, "reason": ""},
        "gate_interview": {"pass": False, "reason": ""},
        "three_second_test": {
            "job_target_clear": bool(job) and co.in_text(job, co.canon(text)),
            "strongest_point": _clip(heads[0], 78) if heads else "简历里没有可识别的经历条目",
            "readable_in_3s": len(ctx["longs"]) <= 2 and bool(_found_roots(text)),
            "long_sentences": ctx["longs"][:3],
        },
        "format_review": format_review,
        "showcase": showcase,
        "jd_match": jd_match,
        "verdict": co.expected_verdict(overall),
        "overall_score": overall,
        "one_line_summary": "",
        "dimension_scores": dims,
        "hard_blockers": [],
        "issues": issues,
        "rewrites": rewrites,
        "number_audit": audit,
        "followup_risks": followup,
        "missing_info": _missing_info(text, ctx, jd_match),
        "next_actions": [],
        "before_submit": _before_submit(issues),
    }
    doc["gate_hr"] = {
        "pass": co.gate_hr_expected(doc),
        "reason": (
            "格式会让人看不到内容，初筛直接不过" if co.format_is_blocking(doc)
            else f"岗位匹配 {dims['role_fit']['score']}/5、结果量化 {dims['impact']['score']}/5，"
                 f"按初筛公式需要 role_fit≥3 且 impact≥2"
        ),
    }
    doc["gate_interview"] = {
        "pass": co.gate_interview_expected(doc),
        "reason": f"证据质量 {dims['evidence_quality']['score']}/5"
                  f"（需要 ≥3），高风险追问 {sum(1 for f in followup if f['risk'] == 'high')} 条（最多 1）",
    }
    doc["next_actions"] = _next_actions(dims, format_review, industry)
    if industry.strip():
        # 只在用户真的选了行业时才写这个字段：老报告/老快照没有它，
        # 加了空值会让「按行业权重评」这句话变得不可信。
        doc["industry"] = industry.strip()
    # 分数是规则算出来的，摘要必须说清楚，别让人误以为这是模型评审
    doc["one_line_summary"] = (
        f"规则引擎评测（未调用大模型）：{overall} 分，{len(issues)} 条可机械确认的问题，"
        f"先按下面第 1 条改；要语义级改写请用大模型模式"
    )[:250]
    return doc


def review_text(text: str, job: str = "", jd: str = "", image_known: bool = False,
                industry: str = ""):
    """返回 (doc, 门禁结果)。调用方据此决定能不能展示。"""
    import quality_gate

    doc = build(text, job, jd, image_known=image_known, industry=industry)
    gate = quality_gate.evaluate(doc, text, industry=industry)
    return doc, gate


def main() -> int:
    ap = argparse.ArgumentParser(description="规则引擎评测（不调用模型）")
    ap.add_argument("path", help="简历文本文件（.txt）")
    ap.add_argument("--job", default="", help="目标岗位")
    ap.add_argument("--jd", default="", help="JD 原文")
    ap.add_argument("--industry", default="", help="行业键（见 config/rubric.yaml 的 industries）")
    ap.add_argument("--json", action="store_true", help="打印完整 JSON")
    args = ap.parse_args()

    text = Path(args.path).read_text(encoding="utf-8")
    doc, gate = review_text(text, args.job, args.jd, industry=args.industry)
    if args.json:
        print(json.dumps(doc, ensure_ascii=False, indent=2))
    else:
        import review as review_mod

        print(review_mod.render(doc, Path(args.path), args.job, ["规则引擎"], [], text,
                                quality=gate if gate.get("eligible") else None))
    print(f"\n[gate] eligible={gate.get('eligible')} "
          f"blockers={len(gate.get('blockers') or [])} "
          f"warnings={len(gate.get('warnings') or [])}", file=sys.stderr)
    for p in (gate.get("blockers") or [])[:5]:
        print(f"  - [{p.get('code')}] {p.get('message')}", file=sys.stderr)
    return 0 if gate.get("eligible") else 1


if __name__ == "__main__":
    raise SystemExit(main())
