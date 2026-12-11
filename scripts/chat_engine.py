"""对话改稿引擎：把「用户一句话」变成「可确认的补丁」，再变成「新版本 + 新分数」。

四条产品要求直接钉在这里：
1. 所有模型调用都用调用方传进来的 LLMConfig（访客自己的 key）。这里**没有**任何
   "回退到服务器 key" 的分支——一旦回退，别人用你的额度就变成默认行为了。
2. 评分标准主体不变：重评走同一个 prompt 模板与同一个 quality_gate，不改 rubric。
3. 内容与排版分开：每条补丁的 category 由 patch_protocol 按字符算，不采信模型自报。
4. 上下文只带「当前全文 + 上一轮问题 + rubric 摘要 + 最近 3 轮 + 结构化摘要」。
   全量历史只会让第 5 轮开始又慢又贵，而且更不听话。
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import jd_keywords
import patch_protocol
import quality_gate
import review as review_mod
import rubric
import run_eval
import tailor_protocol
import version_diff

STAGES = ("理解", "提改法", "校验事实", "重评")

HISTORY_TURNS = 3          # 只带最近 3 轮对话
ISSUES_IN_CONTEXT = 6      # 上一轮报告里带前 6 条问题
MAX_FILLS = 10

SYSTEM = """你是简历改稿助手。你只做一件事：把用户这一句指令变成「可确认的补丁」，由用户逐条决定采用与否。

硬性规则（违反任何一条，整轮的补丁都会被丢弃）：
1. 只输出 JSON 对象，形如：
   {"reply": "一句话说清改哪、为什么、你要自己补什么",
    "patches": [{"id": "p1", "quote": "简历里逐字存在的原文片段", "new_text": "替换后的文本",
                 "why": "为什么这么改", "fact_delta": "none", "needs_user_confirm": false}]}
2. `quote` 必须是当前简历里**逐字存在**的一段（10~120 字），不要改写、不要合并多行、不要加省略号。
3. `new_text` 里不许出现简历原文没有的数字。需要数据时写占位符 `«待补：具体指标»`，由用户自己填。
4. 最多 5 条补丁。宁可只改 1 条改对，也不要给 5 条凑数。
5. `fact_delta` 只能取 `none` / `wording` / `number_added` / `ownership_upgrade` / `scope_change`；
   只要不是 `none`，`needs_user_confirm` 必须为 `true`（让用户确认他真做过这件事）。
6. 你自己不打分、不改评分标准、不给总分。分数由系统在应用补丁后重新评。
7. 排版类改动只允许动空格、标点、换行、分隔符；动到任何实词就算内容改动，必须如实标 `fact_delta`。
8. 用户说「只改某个板块」时，所有 `quote` 都必须来自那个板块；在简历里找不到该板块就直说，不要编。
9. 这句话不需要改、或者你没有把握时：`patches` 返回空数组，在 `reply` 里说明原因。不要为了给结果而硬改。
10. `reply` 用中文，不超过 200 字，不要复述规则、不要客套。

评分标准摘要（只用于判断「什么该改」，不要在回复里复述）：
__BRIEF__
"""

REPAIR_NOTE = """你上一次的输出没法用：{reason}

请重新输出**完整的** JSON 对象（不要解释、不要 Markdown 代码块之外的文字、不要遗漏字段）。
特别注意：`quote` 必须是简历里逐字存在的原文片段；`new_text` 里不许出现原文没有的数字。
除上述要求外，其余规则保持不变。"""

TAILOR_PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "tailor-v1.md"

TAILOR_CTX = """## 当前简历全文
{text}

## 目标岗位
{job}

## 目标岗位 JD（完整）
{jd}

## JD 关键词比对（代码统计，可直接采信）
已命中：{hits}
缺口：{gaps}
覆盖率：{coverage}

## 上一轮评审发现的问题（挑和这个岗位相关的用）
{issues}

请按系统提示的硬性规则输出 JSON。只改真实存在的内容；缺数字留 [待补充：口径]。
"""


def tailor_system() -> str:
    """读定向改写的系统提示。读不到就报错，不悄悄退回聊天用的那套提示。"""
    return TAILOR_PROMPT_PATH.read_text(encoding="utf-8")


def _num(key: str, default):
    """读 rubric 里的数字，缺键就退回默认值。

    rubric.num() 在缺键时会抛错（这是它的设计：宁可炸也不要静默用错阈值）。
    但提示词摘要属于"少一个格不影响主流程"的场景，所以这里显式兜底并留痕。
    """
    try:
        return rubric.num(key)
    except Exception:  # noqa: BLE001 - 缺键/类型不对都退回默认值
        return default


def rubric_brief() -> str:
    """把 rubric.yaml 里的关键数字拼成一段摘要。

    从配置读而不是写死：这套阈值在 v2.0 已经被抽成单一真源，
    这里再抄一份就等于把"两套标准"的老毛病请回来。
    """
    w = rubric.weights()
    total = sum(v for v in w.values() if isinstance(v, (int, float)))
    scale = 100 if total and total <= 1.5 else 1   # 配置里可能写成 0.25，也可能写成 25
    pct = {k: (v * scale if isinstance(v, (int, float)) else v) for k, v in w.items()}
    pct = {k: (int(v) if isinstance(v, float) and v.is_integer() else v) for k, v in pct.items()}
    long_chars = _num("readability.long_sentence_chars", 60)
    min_q = _num("evidence.min_quote", 6)
    max_q = _num("evidence.max_quote", 200)
    role_min = _num("gates.hr.role_fit_min", 3)
    impact_min = _num("gates.hr.impact_min", 2)
    eq_min = _num("gates.interview.evidence_quality_min", 3)
    strong = _num("verdict.strong_pass_min", 80)
    pass_min = _num("verdict.pass_min", 65)
    mid = _num("verdict.borderline_min", 50)
    pages_chars = _num("format.pages_chars", 900)
    return (
        f"- 五个维度与权重：岗位匹配 {pct.get('role_fit')}% / 成果量化 {pct.get('impact')}% / "
        f"证据质量 {pct.get('evidence_quality')}% / 结构可读性 {pct.get('structure')}% / 竞争力 {pct.get('competitiveness')}%\n"
        f"- 单句超过 {long_chars} 字算长句，要拆\n"
        f"- 事实引用长度必须在 {min_q}~{max_q} 字之间，且能回指原文\n"
        f"- 初筛通过需要：岗位匹配 ≥{role_min} 且 成果量化 ≥{impact_min}\n"
        f"- 面试通过需要：证据质量 ≥{eq_min}\n"
        f"- 结论分档：≥{strong} 强通过 / ≥{pass_min} 通过 / ≥{mid} 边缘 / 其余淘汰\n"
        f"- 一页约 {pages_chars} 字，超了就是排版问题"
    )


def _issues_brief(doc: dict | None) -> str:
    """上一轮评审的问题清单（最多 6 条），给模型当"当前该先改什么"。"""
    if not doc:
        return "（这份简历还没有评审报告，先按通用标准改）"
    rows = []
    for it in (doc.get("issues") or [])[:ISSUES_IN_CONTEXT]:
        if not isinstance(it, dict):
            continue
        where = (it.get("where") or "").strip()
        problem = (it.get("problem") or it.get("issue") or "").strip()
        fix = (it.get("fix") or "").strip()
        assertion = it.get("assertion") or "judgment"
        if problem:
            rows.append(f"- [{assertion}] {where}：{problem}" + (f" → 建议：{fix}" if fix else ""))
    if not rows:
        return "（报告里没有列出的问题）"
    return "\n".join(rows)


def _summary_brief(summary: dict) -> str:
    """结构化摘要：已采纳 / 已拒绝 / 待确认。避免模型反复推荐你否掉的改法。"""
    parts = []
    for key, label in (("accepted", "已采纳"), ("rejected", "已拒绝"), ("pending", "待确认")):
        items = summary.get(key) or []
        if items:
            parts.append(f"{label}：" + "；".join(items[-5:]))
    return "\n".join(parts) if parts else "（这是第一轮，还没有已采纳或已拒绝的改法）"


def build_messages(
    *,
    text: str,
    job: str,
    jd: str,
    doc: dict | None,
    history: list[dict],
    summary: dict,
    message: str,
) -> list[dict]:
    # 用 replace 而不是 str.format：SYSTEM 里含 JSON 示例（{"reply": ...}），
    # format 会把花括号当占位符，直接 KeyError: '"reply"'
    system = SYSTEM.replace("__BRIEF__", rubric_brief())
    ctx = [
        "## 当前简历全文",
        text,
        "",
        "## 上一轮评审发现的问题",
        _issues_brief(doc),
        "",
        "## 已经发生过的事",
        _summary_brief(summary),
    ]
    if jd.strip():
        ctx += ["", "## 目标岗位 JD", jd.strip()[:1200]]
    messages: list[dict] = [{"role": "system", "content": system}]
    for turn in history[-HISTORY_TURNS:]:
        messages.append({"role": turn["role"], "content": turn["content"]})
    messages.append({"role": "user", "content": "\n".join(ctx) + "\n\n## 用户这一句\n" + message})
    return messages


def _fills_to_numbers(fills: dict[str, str]) -> set[str]:
    import check_output
    out: set[str] = set()
    for v in (fills or {}).values():
        out |= check_output.numbers_in(str(v))
    return out


class ChatSession:
    """一次「边聊边改」的会话：绑定一条版本链，所有动作都能追溯到版本号。"""

    def __init__(
        self,
        store,
        doc_id: str,
        *,
        job: str = "",
        jd: str = "",
        config=None,
        prompt_version: str | None = None,
        repeat: int = 1,
        industry: str = "",
    ):
        self.store = store
        self.doc_id = doc_id
        self.job = job
        self.jd = jd
        # 行业决定五维权重。工作台必须沿用评审时那套，否则「70 → 72」里
        # 混着两把尺子的差，用户会以为改坏了。
        self.industry = (industry or "").strip().lower()[:32]
        self.config = config
        self.prompt_version = prompt_version or run_eval.DEFAULT_PROMPT_VERSION
        self.repeat = max(1, min(3, int(repeat or 1)))
        self.history: list[dict] = []
        self.summary = {"accepted": [], "rejected": [], "pending": []}
        self.patches: list[patch_protocol.Patch] = []
        # 定向改写待采纳的改动。和上面的 patches 分开存：
        # 用户可能一边定向改一边聊微调，两批混在一起「采纳」就会互相串。
        self.tailor_changes: list[patch_protocol.Patch] = []

    # ------------------------------------------------------------ 内部
    def current(self) -> dict:
        return self.store.latest(self.doc_id)

    def _previous_doc(self, version: int) -> dict | None:
        return self.store.load_review(self.doc_id, version)

    # ------------------------------------------------------------ 对话
    def send(self, message: str) -> dict:
        """一轮对话。返回 {ok, reply, patches, problems}；格式不对会重试一次后明确报错。"""
        if self.config is None:
            # 没 Key 也要能用工作台：不调模型，只按规则告诉你差在哪、怎么自己改。
            return self._rules_reply(message)
        text = self.current()["text"]
        doc = self.store.load_review(self.doc_id, self.current()["version"])
        messages = build_messages(
            text=text, job=self.job, jd=self.jd, doc=doc,
            history=self.history, summary=self.summary, message=message,
        )

        reason = ""
        for attempt in (1, 2):
            try:
                raw = run_eval.chat(messages, json_mode=True, config=self.config)
            except run_eval.LLMError as exc:
                # key/余额/地址问题：重试只会继续烧用户的钱，直接往上抛
                raise
            try:
                reply, patches, problems = patch_protocol.parse(raw)
            except patch_protocol.PatchFormatError as exc:
                reason = str(exc)
                if attempt == 1:
                    messages = messages + [
                        {"role": "assistant", "content": (raw or "")[:400]},
                        {"role": "user", "content": REPAIR_NOTE.format(reason=reason)},
                    ]
                    continue
                # 第二次还不行就明说。绝不悄悄降级成纯文本——用户会以为补丁生效了
                return {
                    "ok": False,
                    "code": "CHAT_FORMAT",
                    "message": "没听懂，换个说法（模型这次没按格式返回，什么都没改）。",
                    "detail": reason,
                }

            self.patches = patches
            self.history.append({"role": "user", "content": message})
            self.history.append({"role": "assistant", "content": reply or "（无文字回复）"})
            self.history = self.history[-HISTORY_TURNS * 2:]
            return {
                "ok": True,
                "reply": reply,
                "patches": [
                    {**p.to_dict(), "issues": patch_protocol.fact_issues(p, text)}
                    for p in patches
                ],
                "problems": problems,
                "version": self.current()["version"],
            }
        return {"ok": False, "code": "CHAT_FORMAT", "message": "没听懂，换个说法。"}

    # ------------------------------------------------------------ 无 Key 模式
    def _rules_reply(self, message: str) -> dict:
        """没有 Key 时的对话：不调模型，按同一套规则回答。

        这里刻意不生成补丁——补丁要「原文 → 新文」逐字对得上，靠规则拼出来的句子
        只会在简历里塞进机器腔。没有模型就老实说「我不改句子，我告诉你差在哪」，
        改由用户自己在右侧编辑并重评。
        """
        import local_engine

        text = self.current()["text"]
        doc, _quality = local_engine.review_text(
            text, self.job, self.jd, industry=self.industry
        )
        issues = doc.get("issues") or []
        actions = doc.get("next_actions") or []
        score = doc.get("overall_score")

        lines = [
            "**无 Key 模式**：不调模型，用和「基础评测」同一套规则回答（同一套量表、"
            "同一套权重、同一套门槛），所以分数和报告页对得上。"
        ]
        if score is not None:
            lines.append(f"当前这一版按规则算 {score} 分。")
        if message:
            lines.append(
                f"你说的「{message[:40]}」要逐句改写才能落地；规则这边只能指到位置。"
                "想让我真的动句子，在上面的 Key 里填一个再问一次。"
            )
        if issues:
            lines.append("")
            lines.append("现在最该动的三处：")
            for it in issues[:3]:
                head = it.get("issue") or ""
                fix = it.get("fix") or it.get("why") or ""
                ev = (it.get("evidence") or "").strip().replace("\n", " ")
                if len(ev) > 46:
                    ev = ev[:46] + "…"
                lines.append(f"- **{head}**" + (f"（原文：{ev}）" if ev else ""))
                if fix:
                    lines.append(f"  怎么改：{fix}")
        if actions:
            lines.append("")
            lines.append("按顺序做这几件事就够：")
            for i, a in enumerate(actions[:3], 1):
                lines.append(f"{i}. {a.get('action')}" + (
                    f"（约 {a.get('est_minutes')} 分钟）" if a.get("est_minutes") else ""
                ))
        lines.append("")
        lines.append("自己改也行：点右侧标题旁的「自己改这一版」，改完保存会存成新版本并立刻重评。")
        reply = "\n".join(lines)

        self.history.append({"role": "user", "content": message})
        self.history.append({"role": "assistant", "content": reply})
        self.history = self.history[-HISTORY_TURNS * 2:]
        return {
            "ok": True,
            "manual": True,
            "reply": reply,
            "patches": [],
            "problems": [],
            "version": self.current()["version"],
            "score": score,
        }

    # ------------------------------------------------------------ 落地
    def apply(self, patch_ids: list[str], fills: dict[str, str] | None = None) -> dict:
        """把用户勾选的补丁写进新版本，然后重评、报差、给建议。"""
        if not self.patches:
            return {"ok": False, "code": "NO_PATCHES", "message": "还没有可用的补丁，先聊一句。"}

        want = [str(i) for i in (patch_ids or [])]
        chosen = [p for p in self.patches if p.id in want] or self.patches
        fills = {str(k): str(v) for k, v in (fills or {}).items()} or {}
        if len(fills) > MAX_FILLS:
            return {"ok": False, "code": "TOO_MANY_FILLS", "message": f"一次最多填 {MAX_FILLS} 个占位符。"}

        for p in chosen:
            for key, val in fills.items():
                p.new_text = p.new_text.replace(key, val)
            if fills and patch_protocol.PLACEHOLDER_RE.search(p.quote) is None:
                # 用户手填的数字原文没有，来源是用户本人：放行但要打上标记
                p.needs_user_confirm = True

        prev = self.current()
        out = patch_protocol.apply_patches(
            prev["text"], chosen, extra_numbers=_fills_to_numbers(fills)
        )
        if not out["changed"]:
            return {
                "ok": False,
                "code": "NOTHING_APPLIED",
                "message": "这些补丁一条都没能落下：" + patch_protocol.summarize(
                    out["applied"], out["skipped"], out["blocked"]),
                "detail": out,
            }

        record = self.store.append(
            self.doc_id,
            out["text"],
            parent=prev["version"],
            source="patch",
            applied_patch_ids=[a["id"] for a in out["applied"]],
            meta={"fills": fills, "job": self.job, "jd": self.jd},
        )
        self.summary["accepted"].extend(a["why"] or a["id"] for a in out["applied"])
        self.patches = []

        result = {
            "ok": True,
            "version": record["version"],
            "parent": prev["version"],
            "applied": out["applied"],
            "skipped": out["skipped"],
            "blocked": out["blocked"],
            "summary": patch_protocol.summarize(out["applied"], out["skipped"], out["blocked"]),
            "text": out["text"],
        }
        result.update(self._rereview(record, prev, out["text"]))
        return result

    def _model_review(self, text: str):
        """跑模型的那条路。抽出来是因为 _rereview 还要能走规则路径（无 Key 模式）。"""
        case = {"job_target": self.job or "实习岗位", "jd": self.jd,
                "industry": self.industry}
        prompt = run_eval.build_prompt(text, case, version=self.prompt_version)
        doc, scores, quality = review_mod.run_reviews(
            prompt, [], n=self.repeat, resume=text, config=self.config,
            industry=self.industry,
        )
        if self.industry:
            doc["industry"] = self.industry
        return doc, scores, quality

    def _evaluate(self, text: str) -> tuple[dict, list, dict]:
        """按当前引擎评一次分。两种引擎的分不是一把尺子，元信息里要记清楚是谁评的。"""
        if self.config is None:
            import local_engine
            doc, quality = local_engine.review_text(
                text, self.job, self.jd, industry=self.industry
            )
            return doc, [doc.get("overall_score")], quality
        return self._model_review(text)

    def _rereview(self, record: dict, prev: dict, text: str) -> dict:
        """重评新版本并与上一版比。失败也要把原因带回去，不能只说"已更新"。"""
        try:
            doc, scores, quality = self._evaluate(text)
        except quality_gate.QualityGateError as exc:
            reasons = [str(p) for p in getattr(exc, "problems", [])]
            self.store.update_meta(self.doc_id, record["version"], review_status="rejected")
            return {
                "review": {"ok": False, "code": "REVIEW_REJECTED",
                           "message": "新版本没能通过质量门禁，分数不可信。", "reasons": reasons},
                "compare": None,
            }

        eligible = bool(quality.get("eligible"))
        self.store.save_review(self.doc_id, record["version"], doc)
        self.store.update_meta(
            self.doc_id, record["version"],
            score=doc.get("overall_score"), verdict=doc.get("verdict"),
            review_status="ok" if eligible else "rejected",
            # 两种引擎的分数不是一把尺子：元数据必须记住这一版是谁评的
            engine="local-rules" if self.config is None else "llm",
        )

        prev_doc = self._previous_doc(prev["version"])
        compare = version_diff.compare_scores(prev_doc, doc) if prev_doc else {
            "score": {"before": prev.get("score"), "after": doc.get("overall_score"),
                      "delta": (doc.get("overall_score") - prev["score"])
                      if isinstance(prev.get("score"), int) and isinstance(doc.get("overall_score"), int)
                      else None},
            "verdict": {"before": prev.get("verdict"), "after": doc.get("verdict")},
            "dims": [], "gates": {}, "format": {},
        }
        applied_status = version_diff.check_applied(prev_doc, text) if prev_doc else []

        delta = (compare.get("score") or {}).get("delta")
        advice = ""
        if isinstance(delta, int) and delta < 0:
            advice = f"这版比上一版低 {abs(delta)} 分，可以撤回（撤销会回到 v{prev['version']}）。"
        elif isinstance(delta, int) and delta > 0:
            advice = f"比上一版高 {delta} 分。"

        return {
            "review": {"ok": eligible, "score": doc.get("overall_score"),
                       "verdict": doc.get("verdict"), "scores": scores,
                       "doc": doc},
            "compare": compare,
            "applied_status": applied_status,
            "advice": advice,
        }

    # ------------------------------------------------------------ 按 JD 定向
    def set_jd(self, jd: str) -> dict:
        """更新目标岗位 JD 并当场重评当前版本。

        为什么不新建版本：JD 不是简历内容，改 JD 不产生"新的一版简历"。
        但分数必须跟着变——JD 决定关键词匹配与岗位贴合，用户改完 JD 看到分数
        没动，第一反应会是"这功能没生效"。
        """
        self.jd = (jd or "").strip()[:6000]
        cur = self.current()
        before = cur.get("score")
        try:
            doc, _scores, quality = self._evaluate(cur["text"])
        except quality_gate.QualityGateError as exc:
            reasons = [str(p) for p in getattr(exc, "problems", [])]
            self.store.update_meta(self.doc_id, cur["version"], review_status="rejected")
            return {"ok": False, "code": "REVIEW_REJECTED",
                    "message": "换 JD 后这一版没能通过质量门禁，分数不可信。",
                    "reasons": reasons}
        self.store.save_review(self.doc_id, cur["version"], doc)
        self.store.update_meta(
            self.doc_id, cur["version"],
            score=doc.get("overall_score"), verdict=doc.get("verdict"),
            review_status="ok" if quality.get("eligible") else "rejected",
            engine="local-rules" if self.config is None else "llm",
        )
        kw = jd_keywords.compare(self.jd, cur["text"])
        score = doc.get("overall_score")
        delta = score - before if isinstance(score, int) and isinstance(before, int) else None
        return {
            "ok": True,
            "version": cur["version"],
            "jd_chars": len(self.jd),
            "score": score,
            "before": before,
            "delta": delta,
            "verdict": doc.get("verdict"),
            "keywords": kw,
            "coverage": kw.get("coverage"),
        }

    def tailor(self, jd: str | None = None) -> dict:
        """按 JD 出「整份简历的定向改写」，返回待用户勾选的改动，不落版本。"""
        if jd is not None:
            self.jd = (jd or "").strip()[:6000]
        text = self.current()["text"]
        if not self.jd:
            return {"ok": False, "code": "TAILOR_NEEDS_JD",
                    "message": "先填目标岗位 JD：粘正文或贴招聘链接抓取。"}
        if len(self.jd) < 80:
            return {"ok": False, "code": "TAILOR_JD_TOO_SHORT",
                    "message": f"JD 只有 {len(self.jd)} 字，太短了（至少 80 字），"
                               "多半只粘了岗位名称。把职责和要求一起粘过来。"}
        kw = jd_keywords.compare(self.jd, text)

        if self.config is None:
            import local_engine
            doc, _q = local_engine.review_text(
                text, self.job, self.jd, industry=self.industry
            )
            return {
                "ok": True, "mode": "rules", "summary": "",
                "changes": [], "checklist": tailor_protocol.checklist(doc, kw["gaps"]),
                "keywords": kw, "coverage": kw.get("coverage"),
                "version": self.current()["version"],
                "message": "规则模式不改句子，只给缺口和位置。要逐句改写，填一个 Key 再点一次。",
            }

        doc = self.store.load_review(self.doc_id, self.current()["version"])
        ctx = TAILOR_CTX.format(
            text=text,
            job=self.job or "（未填）",
            jd=self.jd,
            hits="、".join(kw["hits"][:12]) or "（无）",
            gaps="、".join(kw["gaps"][:12]) or "（无）",
            coverage=f"{kw['coverage'] * 100:.0f}%（{len(kw['hits'])}/{kw['total']}）",
            issues=_issues_brief(doc),
        )
        messages = [
            {"role": "system", "content": tailor_system()},
            {"role": "user", "content": ctx},
        ]
        reason = ""
        for attempt in (1, 2):
            raw = run_eval.chat(messages, json_mode=True, config=self.config)
            try:
                summary, changes, problems = tailor_protocol.parse(raw)
            except tailor_protocol.TailorFormatError as exc:
                reason = str(exc)
                if attempt == 1:
                    messages = messages + [
                        {"role": "assistant", "content": (raw or "")[:400]},
                        {"role": "user", "content": REPAIR_NOTE.format(reason=reason)},
                    ]
                    continue
                return {"ok": False, "code": "TAILOR_FORMAT",
                        "message": "模型这次没按格式返回，什么都没改。再点一次试试。",
                        "detail": reason}

            patches, dropped = tailor_protocol.to_patches(text, changes)
            if not patches:
                return {
                    "ok": False, "code": "TAILOR_NO_MATCH",
                    "message": "模型给的改动在原文里一句都对不上，全部丢弃了。再点一次，或换个模型。",
                    "dropped": dropped[:5],
                }
            self.tailor_changes = patches
            return {
                "ok": True, "mode": "model", "summary": summary,
                "changes": tailor_protocol.to_dicts(patches, text),
                "dropped": dropped, "problems": problems,
                "keywords": kw, "coverage": kw.get("coverage"),
                "version": self.current()["version"],
            }
        return {"ok": False, "code": "TAILOR_FORMAT", "message": "模型这次没按格式返回。"}

    def apply_tailor(self, change_ids: list[str], fills: dict[str, str] | None = None) -> dict:
        """把勾选的定向改动落成新版本，然后重评报差。"""
        if not self.tailor_changes:
            return {"ok": False, "code": "TAILOR_EMPTY",
                    "message": "没有待采纳的定向改动，先点一次「定向改写」。"}
        want = [str(i) for i in (change_ids or [])]
        if want:
            chosen = [p for p in self.tailor_changes if p.id in want]
            if not chosen:
                # 勾的编号一个都对不上：绝不能退化成「那就全改吧」，
                # 用户点的是「只采用这几条」，多写一条都是他没同意的事实。
                return {"ok": False, "code": "TAILOR_NO_SELECTION",
                        "message": "勾选的编号对不上任何一条改动，什么都没写。刷新后重新出一次改写。"}
        else:
            chosen = list(self.tailor_changes)
        fills = {str(k): str(v) for k, v in (fills or {}).items()}
        if len(fills) > MAX_FILLS:
            return {"ok": False, "code": "TOO_MANY_FILLS",
                    "message": f"一次最多填 {MAX_FILLS} 个占位符。"}

        for p in chosen:
            for key, val in fills.items():
                p.new_text = p.new_text.replace(key, val)
            if fills:
                p.needs_user_confirm = True

        curr = self.current()
        out = patch_protocol.apply_patches(
            curr["text"], chosen, extra_numbers=_fills_to_numbers(fills)
        )
        # 先把"守卫到底拦了谁"算出来，再决定要不要因为占位符未填而整批回退
        pending = tailor_protocol.pending_fills(chosen)
        if pending and out["applied"]:
            return {
                "ok": False, "code": "TAILOR_NEEDS_FILL",
                "message": f"还有 {len(pending)} 处占位符没填，填完再采纳；"
                           "空着下载会让招聘方看到「[待补充]」。",
                "pending": pending,
                "blocked": out["blocked"],
            }
        if not out["changed"]:
            return {
                "ok": False, "code": "NOTHING_APPLIED",
                "message": "这些改动一条都没能落下：" + patch_protocol.summarize(
                    out["applied"], out["skipped"], out["blocked"]),
                "detail": out,
            }

        record = self.store.append(
            self.doc_id,
            out["text"],
            parent=curr["version"],
            source="tailor",
            applied_patch_ids=[a["id"] for a in out["applied"]],
            meta={
                "fills": fills,
                "job": self.job,
                "jd_chars": len(self.jd),
                "jd_sha256": hashlib.sha256(self.jd.encode("utf-8")).hexdigest(),
                "applied_change_ids": [a["id"] for a in out["applied"]],
            },
        )
        self.tailor_changes = []
        self.patches = []
        result = self._rereview(record, curr, out["text"])
        result.update({
            "ok": True,
            "version": record["version"],
            "parent": curr["version"],
            "applied": out["applied"],
            "skipped": out["skipped"],
            "blocked": out["blocked"],
            "fills": fills,
        })
        return result

    def restore(self, version: int) -> dict:
        """回到历史版本：把旧正文追加成新版本，历史一条不删。"""
        items = self.store.list(self.doc_id)
        versions = [r.get("version") for r in items]
        if version not in versions:
            return {"ok": False, "code": "VERSION_NOT_FOUND",
                    "message": f"没有 v{version} 这一版。",
                    "versions": versions}
        old = self.store.get(self.doc_id, version)
        curr = self.current()
        if (old.get("text") or "") == (curr.get("text") or ""):
            return {"ok": False, "code": "NOTHING_CHANGED",
                    "message": f"当前内容和 v{version} 一样，不用回滚。"}
        record = self.store.append(
            self.doc_id, old["text"], parent=curr["version"],
            source="restore", meta={"from_version": version, "job": self.job},
        )
        result = self._rereview(record, curr, old["text"])
        result.update({"ok": True, "version": record["version"],
                       "restored_from": version, "parent": curr["version"]})
        return result

    def undo(self) -> dict:
        back = self.store.undo(self.doc_id)
        return {"ok": True, "version": back["version"], "text": back["text"],
                "score": back.get("score"), "message": f"已撤回 v{back['version']}。"}
