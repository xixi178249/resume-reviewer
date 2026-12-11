"""从岗位 JD 里抽关键词，并和简历正文对一遍。

为什么不用模型抽：关键词是"能不能被搜到"的问题，靠匹配就够；而且无 Key 模式下
也要能用（只给清单不改句子），调模型会让这条路径直接断掉。

为什么不纯用 n-gram：中文没有空格，2~4 字滑窗会切出「熟悉大模」「岗位要求」这种
跨词碎片，直接当成"简历缺的词"会教用户往简历里塞垃圾。这里改成两条腿：
1. 职场合规词表（约 240 个真实存在的岗位/技术/业务词）——覆盖绝大多数 JD；
2. 英文/数字词原样抽（SQL、A/B、Figma 这类必须保留）；
3. 词表没收录、但在 JD 里重复出现 ≥3 次的 2~4 字片段，作为补充候选。
宁可漏几个，也不要给用户一堆拼不出来的碎片。
"""
from __future__ import annotations

import re

# 这些词在 JD 里高频但没有区分度：抽出来只会变成"简历缺：团队"这种废话
STOPWORDS = {
    "我们", "你们", "他们", "公司", "团队", "岗位", "职位", "工作", "要求", "职责",
    "负责", "参与", "协助", "完成", "进行", "相关", "以上", "以下", "优先", "熟悉",
    "熟练", "掌握", "了解", "具备", "具有", "良好", "优秀", "较强", "一定", "能够",
    "能力", "经验", "背景", "专业", "学历", "本科", "硕士", "博士", "毕业", "在校",
    "全职", "实习", "兼职", "招聘", "简历", "面试", "入职", "薪资", "待遇", "福利",
    "地点", "地址", "时间", "一周", "每天", "长期", "短期", "机会", "发展", "空间",
    "氛围", "环境", "文化", "业务", "产品", "项目", "方向", "领域", "行业", "以及",
    "或者", "并且", "但是", "因为", "所以", "如果", "虽然", "通过", "根据", "对于",
    "关于", "包括", "例如", "比如", "等等", "其他", "任何", "所有", "每个", "这个",
    "那个", "一些", "什么", "怎么", "如何", "为什么", "可以", "需要", "必须", "希望",
    "期待", "欢迎", "加入", "一起", "共同", "持续", "不断", "快速", "高效", "认真",
    "踏实", "主动", "积极", "沟通", "协作", "配合", "推进", "落地", "支持", "提供",
    "建立", "搭建", "设计", "开发", "实现", "优化", "提升", "改善", "维护", "管理",
    "运营", "分析", "研究", "制定", "执行", "跟踪", "评估", "加分", "者优先",
}

# 职场合规词表：只收"招聘方真的会写、简历里真的会写"的词。
# 匹配按长度降序，避免「数据分析」被「数据」抢先命中。
LEXICON = (
    # 产品 / 运营 / 增长
    "大模型", "大语言模型", "机器学习", "深度学习", "算法", "多模态", "推荐系统",
    "搜索", "自然语言处理", "计算机视觉", "知识图谱", "智能客服", "提示词", "微调",
    "评测集", "评测", "向量数据库", "知识库", "Agent", "RAG", "LLM", "NLP",
    "数据分析", "数据挖掘", "数据仓库", "数据治理", "数据质量", "数据可视化",
    "指标体系", "数据看板", "埋点", "归因", "实验设计", "A/B测试", "AB测试",
    "用户增长", "用户画像", "用户调研", "用户访谈", "问卷", "可用性测试",
    "漏斗", "转化率", "留存率", "复购率", "客单价", "付费率", "满意度", "NPS",
    "DAU", "MAU", "ARPU", "LTV", "CAC", "GMV", "ROI", "SKU",
    "活动运营", "内容运营", "社群运营", "用户运营", "私域", "私域流量", "会员体系",
    "精细化运营", "用户生命周期", "分层", "标签体系", "冷启动", "增长黑客",
    "内容策划", "选题", "文案", "涨粉", "直播", "直播带货", "短视频", "电商",
    "电商运营", "店铺", "投放", "渠道", "渠道管理", "品牌", "媒介", "小红书",
    "抖音", "微信生态", "小程序", "公众号", "竞品分析", "需求文档", "PRD",
    "原型", "交互设计", "信息架构", "设计规范", "组件库", "视觉设计", "Figma",
    "Sketch", "Axure", "项目管理", "敏捷", "Scrum", "需求评审", "排期",
    "跨部门", "跨团队", "汇报", "带团队", "团队管理", "培训", "招聘",
    # 商业 / 职能
    "预算", "成本", "毛利", "定价", "商务谈判", "客户成功", "售后", "供应链",
    "库存", "物流", "采购", "财务", "报表", "审计", "合规", "风控", "反欺诈",
    "合同", "法务", "知识产权", "专利",
    # 技术
    "Python", "Java", "Go", "C++", "JavaScript", "TypeScript", "SQL", "Hive",
    "Spark", "Flink", "Kafka", "Redis", "MySQL", "PostgreSQL", "MongoDB",
    "Linux", "Shell", "Git", "Docker", "Kubernetes", "云原生", "微服务",
    "分布式", "高并发", "接口", "前端", "后端", "全栈", "重构", "性能优化",
    "单元测试", "代码评审", "CI/CD", "DevOps", "运维", "监控", "告警",
    "Tableau", "PowerBI", "Excel", "透视表", "BI", "ETL",
    "产品经理", "项目经理", "解决方案", "售前", "实施", "交付",
)

# 词表匹配时按长度降序，长词优先；英文大小写不敏感
_LEX_SORTED = sorted(set(LEXICON), key=lambda w: (-len(w), w.lower()))
_EN_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9+#./\-]{1,19}")
_ZH_RUN = re.compile(r"[\u4e00-\u9fff]+")
_EDGE_CHARS = set("的了和与及或就都也还再又而但把将被给向从对为以于其之此该每各")


def _count(text: str, term: str) -> int:
    if re.fullmatch(r"[A-Za-z0-9+#./\- ]+", term):
        return len(re.findall(rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])", text, re.I))
    return text.count(term)


def extract(jd: str, limit: int = 40) -> list[str]:
    """返回关键词，按「出现次数 → 词长 → 首次出现位置」排序。"""
    text = (jd or "").strip()
    if not text:
        return []

    found: dict[str, int] = {}
    taken_spans: list[tuple[int, int]] = []

    def _mark_all(term: str) -> None:
        for m in re.finditer(re.escape(term), text, re.I):
            taken_spans.append((m.start(), m.end()))

    for term in _LEX_SORTED:
        n = _count(text, term)
        if n:
            found[term] = n
            _mark_all(term)

    for m in _EN_TOKEN.finditer(text):
        tok = m.group(0).strip("./-")
        if len(tok) < 2 or tok.lower() in STOPWORDS:
            continue
        if any(s <= m.start() < e for s, e in taken_spans):
            continue
        if any(tok.lower() == k.lower() for k in found):
            continue
        found[tok] = found.get(tok, 0) + 1

    # 补充：词表外但重复 ≥3 次的 2~4 字片段（新行业术语常先以这种方式出现）
    for run in _ZH_RUN.findall(text):
        for size in (4, 3, 2):
            if len(run) < size:
                continue
            for i in range(len(run) - size + 1):
                g = run[i:i + size]
                if g in STOPWORDS or g in found or g[0] in _EDGE_CHARS or g[-1] in _EDGE_CHARS:
                    continue
                if any(g[j:j + 2] in STOPWORDS for j in range(len(g) - 1)):
                    continue
                n = text.count(g)
                if n >= 3:
                    found[g] = n

    order = sorted(found, key=lambda k: (-found[k], -len(k), text.find(k)))
    return _drop_contained(order)[:limit]


def _drop_contained(terms: list[str]) -> list[str]:
    """去掉被更长关键词包含的纯中文碎片。

    「大模型」「评测集」在词表里，n-gram 那层又会同时产出「大模」「模型」「评测」——
    界面上就变成同一件事列四遍，用户看到的「缺 7 个词」里有一半是同一个词。
    只处理纯中文：`SQL` 被 `MySQL` 包含时两个都要留，那是不同的东西。
    """
    def _cjk(s: str) -> bool:
        return all("\u4e00" <= ch <= "\u9fff" for ch in s)

    kept: list[str] = []
    for t in sorted(terms, key=lambda s: (-len(s), terms.index(s))):
        if _cjk(t) and any(t != k and _cjk(k) and t in k for k in kept):
            continue
        kept.append(t)
    return [t for t in terms if t in kept]


def _hit(token: str, resume_norm: str) -> bool:
    if re.fullmatch(r"[a-z0-9+#./\-]+", token.lower()):
        # 英文按词边界，避免 "ai" 命中 "said"、"go" 命中 "google"
        return re.search(rf"(?<![a-z0-9]){re.escape(token.lower())}(?![a-z0-9])", resume_norm) is not None
    return token.lower() in resume_norm


def compare(jd: str, resume: str, limit: int = 12) -> dict:
    """返回 {hits, gaps, coverage, total}。coverage 只用于展示，不参与打分。"""
    tokens = extract(jd)
    resume_norm = (resume or "").lower()
    hits: list[str] = []
    gaps: list[str] = []
    for t in tokens:
        (hits if _hit(t, resume_norm) else gaps).append(t)
    total = len(hits) + len(gaps)
    coverage = round(len(hits) / total, 2) if total else 0.0
    return {
        "hits": hits[:limit],
        "gaps": gaps[:limit],
        "coverage": coverage,
        "total": total,
    }
