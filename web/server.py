"""本地网站：上传/粘贴简历 → 一页评审报告。

启动：
    python web/server.py                # http://127.0.0.1:8765
    python web/server.py --mock         # 不调模型，用假数据验界面
    python web/server.py --port 9000

只用标准库，不引入 Flask。
"""
from __future__ import annotations

import argparse
import atexit
import base64
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import check_output as check_output_mod  # noqa: E402
import chat_engine  # noqa: E402
import jd_fetch  # noqa: E402
import jd_keywords  # noqa: E402
import ingest  # noqa: E402
import local_engine  # noqa: E402
import rules_page  # noqa: E402
import info_pages  # noqa: E402
import thin_resume  # noqa: E402
import rubric  # noqa: E402
import patch_protocol  # noqa: E402
import quality_gate  # noqa: E402
import run_eval  # noqa: E402
import review as review_mod  # noqa: E402
import version_diff  # noqa: E402
import version_store  # noqa: E402

WEB = Path(__file__).resolve().parent
# VERSION 被 Windows 记事本/PowerShell 存成带 BOM 是常事。BOM 会顺着
# Server 响应头扔进 latin-1 编码，整个服务每次请求都 500 且看不出原因——
# 事故记录：v1.8.1 改版本号后，/api/health 全部「连接被意外关闭」。
try:
    APP_VERSION = (
        (ROOT / "VERSION").read_text(encoding="utf-8").lstrip("\ufeff").strip() or "0.0.0"
    )
except OSError:
    APP_VERSION = "0.0.0"


def _version_label() -> str:
    """页面统一版本标签：「应用 vX · 量表 vY」。

    两个号都从文件现读（仓库根 VERSION、config/rubric.yaml 的 prompt_version），
    不在这里写死任何一处——写死就会重演「页脚 2.7.3、更新日志 2.7.4」的打架。
    """
    try:
        return info_pages.version_label()
    except Exception:  # noqa: BLE001 - 标签算不出来也不该让首页 500
        return ("应用 v" + APP_VERSION) if APP_VERSION else ""


def _page_html(name: str) -> bytes:
    """读 web/ 下的静态页，把 __VERSION_LABEL__ 换成现读标签。

    页面文件本身保持静态可断言（测试直接读 index.html 检查文案），
    版本这种会变的字符串才在响应时注入，两边的校验互不影响。
    """
    text = (WEB / name).read_text(encoding="utf-8")
    return text.replace("__VERSION_LABEL__", _version_label()).encode("utf-8")


def _format_known(doc: dict) -> bool:
    """这份结果到底看没看过排版（visual_level.known 是否为真）。

    前端据此决定徽章用「警告色」还是「中性色」：没看过页面图时，
    「格式有风险」这四个字本身就不该出现（见 review._format_badge 的说明）。
    """
    fr = doc.get("format_review")
    if not isinstance(fr, dict):
        return False
    visual = fr.get("visual_level")
    return isinstance(visual, dict) and visual.get("known") is True


MAX_FILE = 30 * 1024 * 1024          # 单个文件 30MB（业务上限）
# 请求体上限要按 base64 膨胀算：30MB 文件 → 约 40MB JSON，再留点余量。
MAX_BODY = 45 * 1024 * 1024
SESSION_TTL = 30 * 60            # 会话保留 30 分钟
# 「验证 key」只发一句话，超时远小于完整评审，否则用户会以为页面卡死
KEY_CHECK_TIMEOUT = 20
# 验证 key 也要限流：它确实会打一次上游模型（虽然只有几十 token）
KEY_CHECK_PER_HOUR = 10
KEY_CHECK_DAILY = 200

# 留存策略（M8 / v1.13）：公网部署不能假装「历史还在」。
#   local     —— 默认。报告与历史落在 REPORTS_DIR（本地就是仓库里的 reports/），重启还在。
#   ephemeral —— 公开部署用。报告与历史只落在**进程私有临时目录**，进程退出即删，
#                不写 REPORTS_DIR，也不承诺任何留存。
# 为什么要有这个开关：免费 PaaS 的 /tmp 本来就是临时的，重启就丢。页面上有个「历史记录」，
# 人会以为下周一还能找回——那是我们替宿主机撒的谎。宁可当场说清楚。
RETENTION_MODES = ("local", "ephemeral")


def _retention_mode(raw: str | None) -> str:
    """把环境变量解析成 local / ephemeral。

    拼错不能静默当成 ephemeral（会悄悄丢数据），也不能假装成功：
    退回 local 并在启动横幅里喊出来。
    """
    value = (raw or "").strip().lower() or "local"
    return value if value in RETENTION_MODES else "local"


RETENTION = _retention_mode(os.environ.get("RETENTION_NOTICE"))
if (os.environ.get("RETENTION_NOTICE") or "").strip().lower() not in ("", *RETENTION_MODES):
    print(f"[警告] RETENTION_NOTICE={os.environ.get('RETENTION_NOTICE')!r} 不认识，"
          f"按 local 处理（可选 local / ephemeral）")
EPHEMERAL = RETENTION == "ephemeral"

# 报告落盘目录：容器里磁盘是临时的，可用 REPORTS_DIR 指到挂载卷或 /tmp
if EPHEMERAL:
    EPHEMERAL_DIR = Path(tempfile.mkdtemp(prefix="rr-ephemeral-"))
    atexit.register(shutil.rmtree, EPHEMERAL_DIR, True)
    REPORTS = EPHEMERAL_DIR
else:
    REPORTS = Path(os.environ.get("REPORTS_DIR") or (ROOT / "reports")).resolve()
    REPORTS.mkdir(parents=True, exist_ok=True)

RETENTION_NOTICE = (
    "公网版不留历史：报告只存在于当前运行进程，服务重启即清空。要留档请当场下载。"
    if EPHEMERAL else ""
)
# 写进报告正文的那一行：报告会被单独转发，留存政策不能只写在网页上
RETENTION_LINE = (
    "临时保存——服务重启即清空，要留档请当场下载 .md 或 .txt"
    if EPHEMERAL
    else "保存在部署这台机器上（reports/ 目录），不上传到任何第三方；要留档建议下载 .md"
)

# 公开部署时的最低限度防刷：单 IP 每小时 N 次、全站每天 M 次模型调用
RATE_PER_HOUR = int(os.environ.get("RATE_PER_HOUR", "20"))
# 提取是本机解析，不花钱；它和「评审」共用一个 20 次的桶时，一轮自测就能
# 把评审额度耗光（实测 2026-12-09）。分开计，提取给更宽的上限。
EXTRACT_PER_HOUR = int(os.environ.get("EXTRACT_PER_HOUR", "60"))
# 抓招聘链接：这是个「让服务器访问外部地址」的功能，额度必须比评审还紧，
# 否则它会变成一台免费代理。20 次/小时够正常求职者用一整晚。
JD_FETCH_PER_HOUR = int(os.environ.get("JD_FETCH_PER_HOUR", "20"))
DAILY_LIMIT = int(os.environ.get("DAILY_LIMIT", "300"))
RL = {"ips": {}, "day": "", "count": 0}

SESSIONS: dict[str, dict] = {}
LOCK = threading.Lock()
RL_LOCK = threading.Lock()
MOCK = False

HISTORY = REPORTS / ".history.json"
HISTORY_VERSION = 2
MAX_HISTORY = 500
MAX_PREVIEW_TEXT = 200_000


def _safe_stem(name: str) -> str:
    """历史记录名本身就是不带目录的文件 stem；允许中间点号，但禁止路径分隔与隐藏文件。"""
    s = (name or "").strip()
    if not s or s in {".", ".."} or s.startswith(".") \
            or Path(s).name != s or "\x00" in s:
        return ""
    return s


def _valid_review_id(review_id: str) -> bool:
    return bool(re.fullmatch(r"(?:[0-9a-f]{32}|legacy-[0-9a-f]{16})", review_id or ""))


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _review_config_hash(
    job: str, jd: str, visual: bool, repeat: int, engine: str = "llm",
    model: str = "", base_url: str = "", industry: str = "",
) -> str:
    """只有这些配置一致，分数增量才有可比性。不含任何 API Key。

    engine/model/base_url 都要进哈希：规则引擎算出来的 65 分和模型算的 65 分
    不是一回事，混在一起算"涨了 3 分"就是误人。
    industry 同理：同一份简历按金融和按设计权重打分本来就该不同，
    混在一起算增量等于拿两把尺子的读数相减。
    """
    payload = {
        "engine": engine,
        "industry": industry or rubric.INDUSTRY_DEFAULT,
        "job": job,
        "jd_sha256": _sha256(jd),
        "prompt_version": run_eval.DEFAULT_PROMPT_VERSION,
        "gate_version": quality_gate.GATE_VERSION,
        "schema_version": quality_gate.SCHEMA_VERSION,
        "model": model or os.environ.get("DSH_LLM_MODEL", "deepseek-chat"),
        "base_url": base_url or os.environ.get("DSH_LLM_BASE_URL", run_eval.DEFAULT_BASE_URL),
        "thinking": os.environ.get("DSH_LLM_THINKING", "on"),
        "visual": bool(visual),
        "repeat": int(repeat),
    }
    return _sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def _artifact_stem(name: str, review_id: str) -> str:
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name or "resume").strip(" .")
    safe = (safe or "resume")[:80]
    return f"{safe}-{review_id[:12]}"


def _legacy_review_id(stem: str, ts: str, score) -> str:
    raw = f"{stem}\x00{ts}\x00{score}".encode("utf-8")
    return "legacy-" + hashlib.sha256(raw).hexdigest()[:16]


def _empty_history() -> dict:
    return {"version": HISTORY_VERSION, "reviews": []}


def _normalise_history(raw) -> dict:
    """把 v1 的 stem→[runs] 历史转换成 v2；旧报告只保留每个名字最新一份摘要。"""
    if isinstance(raw, dict) and raw.get("version") == HISTORY_VERSION:
        reviews = raw.get("reviews")
        if isinstance(reviews, list):
            return {
                "version": HISTORY_VERSION,
                "reviews": [r for r in reviews if isinstance(r, dict) and r.get("review_id")],
            }
        return _empty_history()

    reviews: list[dict] = []
    if isinstance(raw, dict):
        for stem, runs in raw.items():
            if not isinstance(runs, list) or not runs:
                continue
            safe = _safe_stem(str(stem))
            if not safe or not (REPORTS / f"{safe}.md").exists():
                continue
            last = runs[-1] if isinstance(runs[-1], dict) else {}
            ts = str(last.get("ts") or "")
            score = last.get("score")
            rid = _legacy_review_id(safe, ts, score)
            reviews.append({
                "review_id": rid,
                "name": safe,
                "file_stem": safe,
                "created_at": ts,
                "score": score,
                "verdict": last.get("verdict"),
                "job": last.get("job") or "",
                "jd_provided": bool(last.get("jd")),
                "content_sha256": "",
                "config_hash": "",
                "prompt_version": "",
                "model": "",
                "visual": None,
                "repeat": None,
                "legacy": True,
                "legacy_runs": len(runs),
            })
    reviews.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return {"version": HISTORY_VERSION, "reviews": reviews[:MAX_HISTORY]}


def _history_load() -> dict:
    try:
        raw = json.loads(HISTORY.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return _empty_history()
    return _normalise_history(raw)


def _history_save(data: dict) -> None:
    """原子写 v2 历史。v1 兼容数据在首次写入时转换为 v2。"""
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    tmp = HISTORY.with_name(".history.json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(HISTORY)


def _history_append(entry: dict) -> None:
    with LOCK:
        data = _history_load()
        reviews = [r for r in data["reviews"] if r.get("review_id") != entry["review_id"]]
        reviews.append(entry)
        reviews.sort(key=lambda x: x.get("created_at") or "", reverse=True)
        data["reviews"] = reviews[:MAX_HISTORY]
        _history_save(data)


def _history_remove(review_id: str) -> bool:
    with LOCK:
        data = _history_load()
        kept = [r for r in data["reviews"] if r.get("review_id") != review_id]
        if len(kept) == len(data["reviews"]):
            return False
        data["reviews"] = kept
        _history_save(data)
        return True


def _history_find(review_id: str) -> dict | None:
    if not review_id:
        return None
    for item in _history_load()["reviews"]:
        if item.get("review_id") == review_id:
            return item
    return None


def _history_for_content(content_sha256: str) -> list[dict]:
    if not content_sha256:
        return []
    return [
        r for r in _history_load()["reviews"]
        if r.get("content_sha256") == content_sha256 and not r.get("legacy")
    ]


def _history_public(entry: dict) -> dict:
    file_stem = _safe_stem(entry.get("file_stem") or "")
    md = REPORTS / f"{file_stem}.md" if file_stem else None
    tx = REPORTS / f"{file_stem}.txt" if file_stem else None
    return {
        "review_id": entry.get("review_id"),
        "name": entry.get("name") or entry.get("file_stem") or "未命名",
        "created_at": entry.get("created_at") or "",
        "ts": entry.get("created_at") or "",
        "score": entry.get("score"),
        "verdict": entry.get("verdict"),
        "job": entry.get("job") or "",
        "jd_provided": bool(entry.get("jd_provided")),
        "has_report": bool(md and md.exists()),
        "preview_available": bool(tx and tx.exists()),
        "legacy": bool(entry.get("legacy")),
        "legacy_runs": entry.get("legacy_runs"),
        "visual": entry.get("visual"),
        "repeat": entry.get("repeat"),
    }


def _report_paths(entry: dict) -> dict[str, Path] | None:
    stem = _safe_stem(entry.get("file_stem") or "")
    if not stem:
        return None
    paths = {
        ext: (REPORTS / f"{stem}{ext}").resolve()
        for ext in (".md", ".json", ".txt", ".docx", ".raw.txt", ".retry.txt", ".meta.json")
    }
    if any(REPORTS not in p.parents for p in paths.values()):
        return None
    return paths


def _load_report_doc(entry: dict) -> dict | None:
    """读一份历史评审的原始 JSON。读不到就当没有——不猜。"""
    paths = _report_paths(entry)
    if not paths:
        return None
    try:
        data = json.loads(paths[".json"].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _compare_candidates(limit: int = version_diff.MAX_CANDIDATES) -> list[dict]:
    """最近若干份历史评审，带上脱敏后的正文，用来找"这份简历的上一版"。

    只读，不写历史。旧版记录（legacy）也留着：缺元数据就只比文本，不比分数。
    正文缺失的直接跳过——没有正文就没法做文本比对。
    """
    items = list(_history_load()["reviews"])
    items.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    out: list[dict] = []
    for entry in items[:limit]:
        paths = _report_paths(entry)
        if not paths:
            continue
        try:
            text = paths[".txt"].read_text(encoding="utf-8")
        except OSError:
            continue
        if not text.strip():
            continue
        out.append({**entry, "text": text})
    return out


def _comparability_note(prev_ver: dict, config_hash: str) -> str:
    """这版对比为什么不比分差。理由必须具体——"配置不同"这种话等于没说。"""
    reasons: list[str] = []
    if prev_ver.get("legacy"):
        reasons.append("上次是旧版记录，没留下岗位和模型信息")
    elif prev_ver.get("config_hash") != config_hash:
        reasons.append("上次的岗位、JD、模型或是否发图与这次不同")
    old_prompt = prev_ver.get("prompt_version")
    if old_prompt and old_prompt != run_eval.DEFAULT_PROMPT_VERSION:
        reasons.append(f"上次用的是旧版评分规则（{old_prompt}）")
    return "；".join(reasons)


def _client_ip(handler) -> str:
    """Cloudflare / 反代后面拿真实 IP；本地直连就是 client_address。"""
    for h in ("CF-Connecting-IP", "X-Forwarded-For"):
        v = handler.headers.get(h)
        if v:
            return v.split(",")[0].strip()
    return handler.client_address[0]


def allow_request(
    ip: str, cost: int = 1, limit: int | None = None, daily: int | None = None,
    bucket: str = "review",
) -> tuple[bool, str]:
    """滑动窗口限流。cost = 这次要消耗几次模型调用（评审 3 次就记 3）。

    limit/daily 可覆盖：用自己的 key 的人花的是自己的钱，服务器只出算力，
    没必要拿全站免费额度卡他，但仍要有上限防止被脚本刷。

    bucket 分开计：提取（本机解析、不花钱）和评审（要调模型）共用一个桶时，
    一次完整自测就能把评审额度耗光，而用户在页面上看到的是「提取太频繁」。
    """
    limit = RATE_PER_HOUR if limit is None else limit
    daily = DAILY_LIMIT if daily is None else daily
    now = time.time()
    day = time.strftime("%Y-%m-%d")
    label = {
        "extract": "提取", "review": "评审", "review-byok": "评审",
        "chat": "改稿", "keycheck": "验证 Key", "jd-fetch": "抓取 JD",
    }.get(bucket, bucket)
    key = (bucket, ip)
    with RL_LOCK:
        if RL["day"] != day:
            RL["day"], RL["count"] = day, 0
        if daily and RL["count"] + cost > daily:
            return False, "今天全站名额用完了，明天再来（也可以自己部署一份）"
        hits = [t for t in RL["ips"].get(key, []) if now - t < 3600]
        if limit and len(hits) + cost > limit:
            left = max(0, int(3600 - (now - hits[0]))) if hits else 0
            return False, f"{label}次数已达上限（同一 IP 每小时最多 {limit} 次），约 {left // 60 + 1} 分钟后再试"
        hits.extend([now] * cost)
        RL["ips"][key] = hits
        RL["count"] += cost
        if len(RL["ips"]) > 5000:      # 别让字典无限长
            RL["ips"] = {k: v for k, v in RL["ips"].items() if any(now - t < 3600 for t in v)}
    return True, ""



def gc_sessions() -> None:
    now = time.time()
    with LOCK:
        expired = [k for k, v in SESSIONS.items() if now - v["ts"] > SESSION_TTL]
        for k in expired:
            sess = SESSIONS.pop(k, None) or {}
            # 先清敏感内容再交给 GC，避免图片字节在字典里多留一轮。
            sess["text"] = ""
            (sess.get("images") or []).clear()


# ---------------------------------------------------------------- API
def api_extract(payload: dict) -> dict:
    name = payload.get("name") or "resume"
    b64 = payload.get("b64")
    raw_text = payload.get("text")
    allow_images = payload.get("allow_images") is True

    # 前端/脚本偶尔会把文本包成 {"value": "..."}（PowerShell 的 ConvertTo-Json 就这么干）。
    # 不纠正的话后面 schema 校验拿 dict 去 replace，用户看到的是「服务端异常」。
    if isinstance(raw_text, dict) and isinstance(raw_text.get("value"), str):
        raw_text = raw_text["value"]
    if raw_text is not None and not isinstance(raw_text, str):
        return {"ok": False, "error": "文本字段格式不对：应是字符串", "_status": 400}
    if b64 is not None and not isinstance(b64, str):
        return {"ok": False, "error": "文件字段格式不对：应是 base64 字符串", "_status": 400}

    if raw_text:
        text = ingest.desensitize(ingest.normalize(raw_text))
        images: list[bytes] = []
        kind, notes = "pasted-text", ["来自粘贴的文本"]
    elif b64:
        try:
            blob = base64.b64decode(b64.split(",")[-1])
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "文件内容解析失败"}
        if len(blob) > MAX_FILE:
            return {"ok": False, "error": "文件太大（上限 30MB），压缩后再试", "_status": 413}
        suffix = Path(name).suffix.lower() or ".txt"
        tmpdir = tempfile.TemporaryDirectory(prefix="resume-reviewer-")
        try:
            tmp = Path(tmpdir.name) / f"upload{suffix}"
            tmp.write_bytes(blob)
            ing = ingest.load(tmp, ocr=allow_images, include_images=allow_images)
        except ingest.ImageConsentRequired as exc:
            return {
                "ok": False,
                "code": "IMAGE_CONSENT_REQUIRED",
                "error": str(exc),
                "retryable": True,
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        finally:
            # 正常、业务错误、解析异常都清理本次上传文件。
            tmpdir.cleanup()
        text, images, kind, notes = ing.text, ing.images, ing.kind, ing.notes
    else:
        return {"ok": False, "error": "没有收到文件或文本"}

    # 40 字以下才算「没提取到东西」（v2.4 D4）。原来卡 80 字，把「只写了学校
    # 和一段社团」的草稿也一并拒了——那种简历读得懂，缺的是证据，不是字数。
    thin_cfg = rubric.thin()
    # 乱码/键盘乱敲在提取这一步就说清楚（140 字的 asdf 原来会一路走到评审，
    # 用户先看到「导入成功」，再在几十秒后被「结果未通过校验」退回）。
    if thin_resume.classify(text) == "junk":
        return {
            "ok": False,
            "code": "TEXT_UNREADABLE",
            "error": (
                f"读到了 {len(text)} 字，但里面没有简历内容：像是乱码、键盘乱敲或占位符。"
                f"请换一份文件，或直接粘贴正文（学校、经历、技能任意两块）。"
            ),
            "chars": len(text),
        }
    if len(text) < thin_cfg["min_chars"]:
        return {
            "ok": False,
            "code": "TEXT_TOO_SHORT",
            "error": (
                f"只提取到 {len(text)} 字（低于 {thin_cfg['min_chars']} 字），"
                f"看不出是简历。请换一份文件，或直接粘贴正文（学校、经历、技能任意两块）。"
            ),
            "chars": len(text),
        }

    sid = uuid.uuid4().hex
    gc_sessions()
    stem = Path(name).stem
    content_sha256 = _sha256(text)
    with LOCK:
        SESSIONS[sid] = {
            "text": text,
            "images": images,
            "images_allowed": allow_images,
            "name": stem,
            "kind": kind,
            "notes": notes,
            "content_sha256": content_sha256,
            "ts": time.time(),
        }

    related = _history_for_content(content_sha256)
    prev = _history_public(related[0]) if related else None
    return {
        "ok": True,
        "session_id": sid,
        "chars": len(text),
        "kind": kind,
        "pages": len(images),
        "images_allowed": allow_images,
        "visual_available": bool(images),
        "ocr_used": kind in {"scanned-pdf", "image"},
        "preview": text[:600],
        "resume_text": text[:MAX_PREVIEW_TEXT],
        "text_truncated": len(text) > MAX_PREVIEW_TEXT,
        "notes": notes,
        "runs": len(related),
        "prev": prev,
    }


def api_key_check(payload: dict) -> dict:
    """验证「访客填的 key」能不能用：一次极小的真实调用，最多花几十个 token。

    为什么要有这个接口：不验证的话，用户要等 40 秒才知道 key 填错了；
    验证之后是一秒内给结论。它只回「能不能用、什么模型、多快」，
    永远不回显 key，也不写盘、不进历史。
    """
    api_key = (payload.get("api_key") or "").strip()
    try:
        cfg = run_eval.config_from_request(
            api_key,
            base_url=(payload.get("base_url") or ""),
            model=(payload.get("model") or ""),
        )
    except run_eval.LLMError as exc:
        return {"ok": False, "code": exc.code, "error": exc.message, "retryable": exc.retryable}

    meta = cfg.describe()            # 只含模型名/地址，不含 key
    if MOCK:
        return {"ok": True, "mock": True, "model": meta.get("model"),
                "base_url": meta.get("base_url"), "latency_ms": 0}

    t0 = time.time()
    try:
        run_eval.chat(
            [{"role": "user", "content": "回答两个字：可用"}],
            json_mode=False,
            timeout=KEY_CHECK_TIMEOUT,
            max_tokens=16,           # 只要一个握手，别让验证本身变成一次完整评审
            config=cfg,
        )
    except run_eval.LLMError as exc:
        return {"ok": False, "code": exc.code, "error": exc.message, "retryable": exc.retryable}
    except SystemExit as exc:
        return {"ok": False, "code": "LLM_ERROR", "error": str(exc), "retryable": True}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "code": "LLM_ERROR",
                "error": f"验证失败：{type(exc).__name__}: {exc}", "retryable": True}

    return {
        "ok": True,
        "model": meta.get("model"),
        "base_url": meta.get("base_url"),
        "latency_ms": int((time.time() - t0) * 1000),
    }


# ---------------- M7：SSE 四阶段 + 进程内指标（prd-v2 §3.7） ----------------
# 为什么要流式：一次评审 15~60 秒，页面只有一个转圈，用户不知道是「在算」还是「卡死了」。
# 但只报「已用 N 秒」还不够——要说出现在在干什么。反过来，绝不能编进度条：
# 假进度比没进度更伤信任（§2.2 原话）。
SSE_ENABLED = os.environ.get("ENABLE_SSE", "1") != "0"
JOB_TTL = 600                      # 10 分钟；服务重启即丢，页面提示重试
JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()
STAGE_LABEL = {
    "desensitize": "正在脱敏",
    "format": "正在读格式",
    "check": "正在逐项检验",
    "render": "正在出报告",
}

STARTED_AT = time.time()
METRICS_LOCK = threading.Lock()
METRICS: dict = {
    "requests_total": 0, "review_ok": 0, "review_failed": 0, "refusal": 0,
    "latencies": [], "engines": {}, "stage_ms": {},
}


def _note_stage(stage: str, ms: int) -> None:
    """记一段耗时（prd-v2 §3.7.4 的 stage_ms）。

    为什么不能只记总耗时：等 40 秒时用户想知道"现在在哪一步、是不是卡在模型上"。
    分开记之后，p95 一高就能看出是 check（模型）还是 desensitize（OCR）。
    只保留最近 200 个样本，避免长跑进程内存只涨不落。
    """
    if stage not in STAGE_LABEL:
        return
    ms = max(0, min(int(ms), 600_000))
    with METRICS_LOCK:
        arr = METRICS["stage_ms"].setdefault(stage, [])
        arr.append(ms)
        if len(arr) > 200:
            del arr[:-200]


def _job_new() -> str:
    job_id = uuid.uuid4().hex
    now = time.time()
    with JOBS_LOCK:
        for k, v in list(JOBS.items()):      # 顺手清理过期 job，别让内存只涨不落
            if now - v["created"] > JOB_TTL:
                JOBS.pop(k, None)
        JOBS[job_id] = {"id": job_id, "created": now, "events": [], "final": None}
    return job_id


def _job_push(job_id: str, stage: str, **extra) -> None:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return
        job["events"].append({
            "stage": stage,
            "label": STAGE_LABEL.get(stage, stage),
            "elapsed_ms": int((time.time() - job["created"]) * 1000),
            **extra,
        })


def _job_finish(job_id: str, result: dict) -> None:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job:
            job["final"] = result


def _job_get(job_id: str) -> dict | None:
    with JOBS_LOCK:
        return JOBS.get(job_id)


def _note_review(result: dict, elapsed_ms: int, engine: str) -> None:
    """反应在 /api/metrics 上的那几个数。只累加聚合量，绝不存正文/文件名/IP。"""
    ok = bool(result.get("ok"))
    with METRICS_LOCK:
        METRICS["requests_total"] += 1
        METRICS["review_ok" if ok else "review_failed"] += 1
        if result.get("code") == "REVIEW_VALIDATION_FAILED":
            METRICS["refusal"] += 1
        if ok:
            METRICS["latencies"].append(int(elapsed_ms))
            if len(METRICS["latencies"]) > 500:
                METRICS["latencies"] = METRICS["latencies"][-500:]
        METRICS["engines"][engine] = METRICS["engines"].get(engine, 0) + 1


def _pct(values: list[int], p: float) -> int | None:
    """分位数（线性插值，与 numpy 的默认口径一致）。

    空集合给 None 而不是 0——0 毫秒会被读成「快得不像话」。
    """
    if not values:
        return None
    vals = sorted(values)
    if len(vals) == 1:
        return vals[0]
    pos = (p / 100.0) * (len(vals) - 1)
    lo = int(pos)
    hi = min(len(vals) - 1, lo + 1)
    frac = pos - lo
    return int(round(vals[lo] + (vals[hi] - vals[lo]) * frac))


def api_review_start(payload: dict) -> dict:
    """开一个后台 job，立刻返回 job_id；结果从 /api/review/stream 取。"""
    if not SSE_ENABLED:
        return {"ok": False, "code": "SSE_DISABLED",
                "error": "服务端没开流式（ENABLE_SSE=0），请用同步接口"}
    job_id = _job_new()
    threading.Thread(target=_run_review_job, args=(job_id, payload), daemon=True).start()
    return {"ok": True, "job_id": job_id,
            "stream": f"/api/review/stream?job_id={job_id}", "expires_in": JOB_TTL}


def _run_review_job(job_id: str, payload: dict) -> None:
    t0 = time.time()
    try:
        result = api_review(payload, progress=lambda stage, **kw: _job_push(job_id, stage, **kw))
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        result = {"ok": False, "code": "INTERNAL", "error": f"服务端异常：{exc}"}
    engine = result.get("engine") or "local-rules"
    _note_review(result, int((time.time() - t0) * 1000), engine)
    _job_finish(job_id, result)


def session_for_review(payload: dict) -> tuple[dict | None, dict | None]:
    """评审要用的正文从哪来：优先内存会话，其次页面里带回来的正文。

    为什么要有这条兜底：免费实例闲置会重启，内存里的会话随之清空。旧行为是
    用户看到「会话已过期」就得重新上传，而重新上传又会再花一次提取额度——
    一次重启白扣两次。正文本来就在浏览器里（首页的 `renderPreview` 存在
    `CURRENT_RESUME`，工作台存在 `doc`），让页面把它带回来就行；
    服务端依旧不落盘，隐私承诺不变。
    """
    sid = payload.get("session_id") or ""
    with LOCK:
        sess = SESSIONS.get(sid)
    if sess:
        return sess, None
    text = (payload.get("text") or "").strip()
    if len(text) >= int(rubric.thin()["min_chars"]):
        return {
            "text": text,
            "images": [],
            "images_allowed": False,
            "name": (payload.get("name") or "粘贴的简历")[:80],
            "kind": "paste",
            "notes": ["会话已过期，这次用的是页面里留着的正文"],
            "content_sha256": _sha256(text),
            "ts": time.time(),
        }, None
    return None, {
        "ok": False,
        "code": "SESSION_EXPIRED",
        "error": (
            "会话已过期（免费实例闲置会重启）。页面里还留着正文的话，"
            "直接再点一次评审就行；正文没了才需要重新上传。"
        ),
        "retryable": True,
    }


def _weights_for_api(industry: str | None) -> dict[str, float]:
    """回给客户端的五维权重：认得的行业回它的，认不得（含空串）回落通用。

    跟 `rubric.weights_for` 只差一点：未知键不抛。`rubric` 故意让未知行业抛错，
    因为「按金融权重评」的承诺不能静默失效；但这里只是回显字段，脏值应当由
    review.py 的容错分支给出「认不出，按通用算」的提示，而不是让接口 500。
    """
    try:
        return dict(rubric.weights_for(industry))
    except Exception:  # noqa: BLE001 —— RubricError 之外也不想让回显字段搞挂整次评审
        return dict(rubric.weights_for(None))


def api_review(payload: dict, progress=None) -> dict:
    """评审入口的外壳：只负责统计四阶段耗时，业务逻辑在 _api_review_impl。

    为什么把计时放外壳而不是每个 return 前各写一遍：api_review 有七八个返回点，
    漏一个就让 stage_ms 缺一段，而缺一段的指标比没有指标更容易被误读。
    """
    marks = {"at": time.time(), "stage": None}

    def _stage(stage: str, **extra) -> None:
        now = time.time()
        if marks["stage"]:
            _note_stage(marks["stage"], (now - marks["at"]) * 1000)
        marks["at"], marks["stage"] = now, stage
        if progress:
            progress(stage, **extra)

    try:
        return _api_review_impl(payload, _stage)
    finally:
        if marks["stage"]:
            _note_stage(marks["stage"], (time.time() - marks["at"]) * 1000)


def _api_review_impl(payload: dict, _emit_stage=None) -> dict:
    # _emit_stage 只有 SSE 那条路会传：阶段事件按 prd-v2 §3.7.2 的四段发，
    # 顺序必须严格 1→2→3→4，不许跳段（跳过会被前端读成「已经过了那一步」）。
    # 同步路径也走同一个 _emit_stage（外壳里给的是只计时、不推送的那个）。
    def _p(stage: str, **extra) -> None:
        if _emit_stage:
            _emit_stage(stage, **extra)

    sid = (payload.get("session_id") or "").strip()
    job = (payload.get("job") or "").strip()[:120] or "未提供（按简历里的求职意向推断）"
    jd = (payload.get("jd") or "").strip()[:6000]
    # 行业只用来选一套**已有的**权重档案（v2.3 D1）。传了不认识的值不算错误：
    # 老页面、第三方脚本都可能没有这个字段，直接当「通用」处理，报告里会写清楚。
    industry = (payload.get("industry") or "").strip().lower()[:32]
    # 默认不发送页面图。即使前端误传 visual=true，也必须同时存在用户同意和页面图。
    visual = payload.get("visual") is True

    sess, sess_err = session_for_review(payload)
    if sess_err:
        return sess_err

    # ---- 正文过长：前置拒绝（v2.8）----
    # 5500 字按 900 字/页算已经 6 页，而 schema 里 estimated_pages 的 maximum 是 5。
    # 旧行为是「跑完整轮评审（走模型还要真花钱）才在门禁里报 6 > 5」，
    # 用户白等一轮，还以为是系统坏了。所以这里在评之前就拦住，并告诉他怎么改。
    lim = rubric.limits()
    pages_chars = int(rubric.num("format.pages_chars"))
    body_chars = len((sess.get("text") or "").strip())
    if body_chars > lim["max_chars"]:
        pages = (body_chars + pages_chars - 1) // pages_chars
        return {
            "ok": False,
            "code": "RESUME_TOO_LONG",
            "error": (
                f"正文 {body_chars} 字，约 {pages} 页，超过 {lim['max_pages']} 页上限"
                f"（约 {lim['max_chars']} 字）。招聘方一般只看前两页："
                "删掉与岗位无关的经历，或拆成「主简历 + 项目附录」两份分别评。"
            ),
            "chars": body_chars,
            "max_chars": lim["max_chars"],
            "max_pages": lim["max_pages"],
            "retryable": True,
        }

    # ---- 低信息简历：不评分，先补信息（v2.4 D4）----
    # 放在「用谁的模型」之前：正文本来就不够，先别让用户为一次注定打不准的
    # 评审填 key、也别花他的钱。这里 return 的分支全都不写 reports/，
    # 因为没有分数可存（存一份 0 分会污染历史与分差）。
    thin_mode = thin_resume.classify(sess.get("text") or "")
    if thin_mode == "advisory":
        adv = thin_resume.advise(sess.get("text") or "", job)
        return {
            "ok": True,
            "mode": "advisory",
            "engine": "none",
            "score": None,
            "verdict": None,
            "chars": adv["chars"],
            "advisory": adv,
            "report": thin_resume.to_markdown(adv),
            "session_id": sid,
            "job": job,
            "industry": industry,
            "review_id": "",
            "notices": [],
            "warnings": [],
        }
    if thin_mode in ("junk", "short"):
        # junk 与 short 是两种完全不同的毛病，不能共用一句话：
        # 键盘乱敲 140 字会被判 junk，此时若还说「正文只有 140 字，低于 40 字」，
        # 数字自相矛盾，用户会以为是字数统计坏了，而不是「这段文字读不出简历」。
        n = thin_resume.chars(sess.get("text") or "")
        if thin_mode == "junk":
            msg = (
                f"这段正文有 {n} 字，但读不出任何简历内容：像是乱码、键盘乱敲或占位符。"
                f"换一份文件，或把学校 / 经历 / 技能任意两块粘进来。"
            )
        else:
            cfg = rubric.thin()
            msg = (
                f"正文只有 {n} 字，低于 {cfg['min_chars']} 字，连结构建议都给不了。"
                f"补上「学校/经历/技能」任意两块再来。"
            )
        return {
            "ok": False,
            "code": "RESUME_TOO_THIN",
            "error": msg,
            "chars": n,
            "retryable": True,
        }

    if thin_mode == "full" and thin_resume.no_resume_signal(sess.get("text") or ""):
        # 「够长」不等于「是简历」：140 个随机汉字也超过 120 字，硬评下去会在最后一道
        # 结构校验上失败，用户只看到「这次结果未通过事实与结构校验」，不知道原因。
        # 一条学校/经历/技能/数字都没有的中文正文，先当「不像简历」退回去。
        adv = thin_resume.advise(sess.get("text") or "", job)
        return {
            "ok": False,
            "code": "RESUME_TOO_THIN",
            "error": (
                f"这段正文有 {adv['chars']} 字，但没找到学校、工作或实习经历、技能、奖项、"
                "数字里的任何一项，看着不像一份简历。补上「学校 / 经历 / 技能」任意两块再来，"
                "或换一份文件。"
            ),
            "chars": adv["chars"],
            "retryable": True,
        }

    # ---- 用谁的模型：只有两种——访客自己的 key，或本地规则引擎 ----
    # 站长的 .env key 只给命令行（run_eval / review.py）用，网页永不代用：
    # 别人点开网址就花站长的钱，这条路径必须不存在。
    #
    # mode 是页面上的「按键选项」，由使用者自己点，不由后端猜：
    #   mode="llm"   选了 AI 深度评审 —— 没填 key 就是错，宁可报错也不悄悄降级成规则引擎
    #   mode="local" 选了基础评测     —— 即使输入框里还留着 key 也不调模型
    #   mode 省略    旧客户端/API 直接调 —— 保持原行为（有 key 走模型，没 key 走规则）
    mode = (payload.get("mode") or "").strip().lower()
    if mode not in {"", "llm", "local"}:
        return {"ok": False, "code": "BAD_MODE", "error": "mode 只能是 llm 或 local", "retryable": False}

    api_key = (payload.get("api_key") or "").strip()
    if mode == "local":
        api_key = ""          # 明确选了基础评测，就别偷偷花钱
    if mode == "llm" and not api_key:
        return {
            "ok": False,
            "code": "LLM_NO_KEY",
            "error": "你选了「AI 深度评审」，但还没填自己的 API Key。填上再点开始，或者切回「基础评测」（不需要 Key）。",
            "retryable": False,
            "engine": "llm",
        }

    llm_cfg = None
    engine = "local-rules"
    if api_key:
        try:
            llm_cfg = run_eval.config_from_request(
                api_key,
                base_url=(payload.get("base_url") or ""),
                model=(payload.get("model") or ""),
            )
        except run_eval.LLMError as exc:
            return {"ok": False, "code": exc.code, "error": exc.message, "retryable": False}
        engine = "llm"
    elif MOCK:
        engine = "llm"     # MOCK 是本地假数据自检，不属于"用谁的 key"这件事

    images = (
        sess["images"]
        if visual and sess.get("images_allowed") is True
        else []
    )
    case = {
        "job_target": job,
        "jd": jd or "（未提供 JD，按岗位名与通用标准评估）",
        "background": "",
        "industry": industry,
    }

    try:
        repeat = int(payload.get("repeat") or 1)
    except (TypeError, ValueError):
        repeat = 1
    repeat = max(1, min(3, repeat))   # 最多 3 次，防止误触把额度烧光
    if engine == "local-rules":
        repeat = 1                    # 规则引擎是确定性的，跑三次结果一样，纯浪费

    # 阶段 1/2：脱敏与格式在 /api/extract 已经做过，这里只做「确认」并复用结果，
    # 不能假装又做了一遍（那会让用户的 45 秒预算是假的）。
    _p("desensitize")
    _p("format", pages=sess.get("pages"), chars=len(sess.get("text") or ""))
    _p("check", repeat=repeat)

    if engine == "local-rules":
        # 零成本路径：不调模型，任何简历都能出报告
        try:
            doc, quality = local_engine.review_text(
                sess["text"], job, jd, image_known=bool(images), industry=industry
            )
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return {"ok": False, "error": f"规则评测失败：{exc}"}
        scores = [doc.get("overall_score")]
    elif MOCK:
        raw = run_eval.mock_review(sess["name"], {}, sess["text"])
        quality = quality_gate.evaluate(raw, sess["text"], industry=industry)
        scores = [quality["doc"].get("overall_score")]
    else:
        prompt = run_eval.build_prompt(
            sess["text"], case, run_eval.DEFAULT_PROMPT_VERSION, has_image=bool(images)
        )
        try:
            doc, scores, quality = review_mod.run_reviews(
                prompt, images, repeat, resume=sess["text"], config=llm_cfg,
                industry=industry,
            )
        except run_eval.LLMError as exc:
            # key 无效/余额不足/地址不对：这些是使用者自己一改就好的，必须原样告诉他
            return {
                "ok": False,
                "code": exc.code,
                "error": exc.message,
                "retryable": exc.retryable,
                "engine": engine,
            }
        except quality_gate.QualityGateError as exc:
            return {
                "ok": False,
                "code": exc.code,
                "error": str(exc),
                "details": exc.public_details(),
                "retryable": True,
                "attempts": exc.attempts,
                "engine": engine,
            }
        except SystemExit as exc:
            return {"ok": False, "error": str(exc), "engine": engine}
        except json.JSONDecodeError:
            return {"ok": False, "error": "模型返回的不是合法 JSON，请重试一次", "engine": engine}
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return {"ok": False, "error": f"评审失败：{exc}", "engine": engine}

    # 规则引擎「一条问题都没找到」不等于「输出坏了」：那是「这条简历在规则引擎眼里没硬伤」。
    # 门禁按模型契约要求 issues ≥ 1，对规则引擎不适用——否则一份数字写得齐的好简历
    # 会拿到「这次结果未通过事实与结构校验」，等于告诉用户系统坏了。照常出报告，并说明原因。
    # 只放过「issues 不够」这一类拦截；别的拦截（分数不自洽、编造事实）规则引擎之类照旧拦。
    _ISSUE_ONLY = {"ISSUES_INSUFFICIENT", "SCHEMA_INVALID", "MODEL_OUTPUT_INVALID"}
    NO_ISSUE_BUT_OK = (engine == "local-rules"
                       and bool(quality.get("blockers"))
                       and all(p.get("code") in _ISSUE_ONLY for p in quality["blockers"]))
    if not quality["eligible"] and not NO_ISSUE_BUT_OK:
        return {
            "ok": False,
            "code": quality_gate.QualityGateError.code,
            "error": "这次结果未通过事实与结构校验，没有可作为正式结果交付的版本。请重试一次。",
            "details": [
                {"code": p["code"], "message": p["message"]}
                for p in quality["blockers"][:5]
            ],
            "retryable": engine == "llm",
            "engine": engine,
        }

    if NO_ISSUE_BUT_OK:
        quality = dict(quality, eligible=True, doc=doc,
                       warnings=[{"code": "RULES_NO_ISSUE",
                                  "message": "规则引擎没找到可回指的问题（不是漏检：每条要点都有数字、结构也齐）。"
                                             "想要「有没有说服力」的判断，换大模型评审。"}] + list(quality.get("warnings") or []))
    doc = quality["doc"]
    # 行业落在报告里，不只是「影响这次打分」：后面看报告、比版本、撤回重评
    # 都要知道当时用的是哪套权重，否则 78 分到底是按通用还是按设计算的说不清。
    if industry:
        doc["industry"] = industry
    _p("render")
    src = Path(sess["name"] or "resume")
    review_id = uuid.uuid4().hex
    content_sha256 = sess.get("content_sha256") or _sha256(sess["text"])
    model_name = llm_cfg.model if llm_cfg else "local-rules"
    base_url = llm_cfg.base_url if llm_cfg else ""
    config_hash = _review_config_hash(
        job, jd, bool(images), repeat, engine=engine, model=model_name,
        base_url=base_url, industry=industry,
    )

    related = _history_for_content(content_sha256)
    comparable = [r for r in related if r.get("config_hash") == config_hash]
    prev_entry = comparable[0] if comparable else None
    prev_public = _history_public(prev_entry) if prev_entry else None
    delta = None
    if prev_entry and isinstance(prev_entry.get("score"), int) \
            and isinstance(doc.get("overall_score"), int):
        delta = doc["overall_score"] - prev_entry["score"]
    comparison_note = ""
    if delta is None and related:
        comparison_note = "这份简历评过，但岗位、JD、模型或图片设置与本次不同，不直接比较分差。"

    # 内容变了的新版本：用正文相似度找上一版，做"改前改后"对比。
    # 正文完全一致时 delta 已经说话（那是重评抖动），不再叠一份对比。
    compare = None
    if delta is None:
        prev_ver, sim = version_diff.pick_predecessor(
            _compare_candidates(), sess["text"], exclude_sha=content_sha256
        )
        prev_doc = _load_report_doc(prev_ver) if prev_ver else None
        if prev_ver and prev_doc:
            note = _comparability_note(prev_ver, config_hash)
            compare = version_diff.build(
                prev_ver, prev_doc, prev_ver.get("text") or "", doc, sess["text"],
                sim=sim,
                score_comparable=not note,
                config_note=note,
            )
            if compare:
                comparison_note = ""   # 对比块自己会解释，不重复一句

    warning_msgs = [p["message"] for p in quality["warnings"]]
    # 行业是枚举选择器，认不出来就当通用算——但必须让用户知道自己填的那格没生效，
    # 否则他会以为"投金融"评过了，其实用的是通用权重。
    if industry and not check_output_mod.industry_known({"industry": industry}):
        warning_msgs.insert(0, f"行业「{industry}」不在配置里，已按通用权重评分。")
    body = review_mod.render(
        doc, src, job, sess["notes"], warning_msgs[:3], sess["text"], scores, delta,
        quality=quality, compare=compare, trust=api_metrics(),
        retention=RETENTION_LINE,
    )
    block = review_mod.paste_md(doc, sess["text"])

    file_stem = _artifact_stem(src.stem, review_id)
    paths = _report_paths({"file_stem": file_stem})
    if not paths:
        return {"ok": False, "error": "报告文件名生成失败，请换一个文件名再试"}
    created: list[Path] = []
    try:
        REPORTS.mkdir(parents=True, exist_ok=True)
        paths[".md"].write_text(body, encoding="utf-8", newline="\n")
        created.append(paths[".md"])
        paths[".json"].write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        created.append(paths[".json"])
        # 旁挂元数据：把「这次有没有对比到上一版、改写改没改」留下来。
        # 单独一个文件而不是塞进 doc：.json 是评分结果本身，别的工具（标注、基准）
        # 会直接把它当 doc 解析，加字段会让那些地方莫名报「多余字段」。
        # 没有 compare 也写——「评过但没上一版」本身是计算落实率时需要的信息。
        meta = {
            "review_id": review_id,
            "name": src.stem,
            "file_stem": file_stem,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "engine": engine,
            "model": model_name,
            "base_url": base_url,
            "schema_version": doc.get("schema_version"),
            "overall_score": doc.get("overall_score"),
            "verdict": doc.get("verdict"),
            "compare": compare,
        }
        meta_path = REPORTS / f"{file_stem}.meta.json"
        try:
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            created.append(meta_path)
        except OSError:
            pass   # 元数据写不了不该让整个报告失败：报告才是用户要的东西
        paths[".txt"].write_text(sess["text"], encoding="utf-8", newline="\n")
        created.append(paths[".txt"])
        try:
            review_mod.write_docx(body, paths[".docx"], title=f"简历评审 · {src.stem}")
            created.append(paths[".docx"])
        except Exception:  # noqa: BLE001
            pass
    except OSError as exc:
        for path in created:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        return {"ok": False, "error": f"报告写入失败：{exc}", "retryable": True}

    entry = {
        "review_id": review_id,
        "name": src.stem,
        "file_stem": file_stem,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "score": doc.get("overall_score"),
        "verdict": doc.get("verdict"),
        "job": job,
        "jd_provided": bool(jd),
        "content_sha256": content_sha256,
        "config_hash": config_hash,
        "prompt_version": run_eval.DEFAULT_PROMPT_VERSION,
        "model": model_name,
        "engine": engine,
        "industry": industry,
        "visual": bool(images),
        "repeat": repeat,
        "legacy": False,
    }
    try:
        _history_append(entry)
    except Exception as exc:  # noqa: BLE001
        for path in created:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        return {"ok": False, "error": f"历史记录写入失败，报告未保留：{exc}", "retryable": True}

    return {
        "ok": True,
        "report": body,
        "paste": block,
        "name": src.stem,
        "review_id": review_id,
        "score": doc.get("overall_score"),
        "verdict": doc.get("verdict"),
        "gates": {
            "hr": bool((doc.get("gate_hr") or {}).get("pass")),
            "interview": bool((doc.get("gate_interview") or {}).get("pass")),
        },
        "format": (doc.get("format_review") or {}).get("verdict"),
        # 分数卡上的格式徽章必须和报告顶部那句一模一样：报告用 _format_badge()
        # 判「有没有看过页面图」，分数卡以前直接读原始 verdict，于是出现
        # 「报告说格式未评、分数卡说格式有风险」的自相矛盾（外部评测点过）。
        "format_label": review_mod._format_badge(doc.get("format_review") or {}),
        "format_known": _format_known(doc),
        "delta": delta,
        "comparison_note": comparison_note,
        "prev": prev_public,
        "compare": compare,
        "engine": engine,
        "model": model_name,
        "industry": industry,
        # 使用者自己点的是哪一种：llm / local（旧客户端没传就是按有没有 key 推出来的）
        "mode": mode or ("llm" if engine == "llm" else "local"),
        # 标准版本：与 engine/model/base_url 无关，所有人同一套量表
        "rubric_version": run_eval.DEFAULT_PROMPT_VERSION,
        # 权重按「用户实际选的行业」回，不是永远回通用那套（v2.10.1 修）：
        # 之前这里写死 check_output_mod.WEIGHTS，选「设计」时接口仍报通用的
        # 25/25/20/15/15，而总分明明是按设计权重重算的——客户端拿这个字段去
        # 解释「为什么 64 变 62」会解释反。未知行业回落通用：industry 是外部
        # 传入的脏值，校验与提示在 review.py（它会说明「认不出，按通用算」）。
        "weights": _weights_for_api(industry),
        "errors": [],
        "warnings": warning_msgs[:3],
        "filtered": len(quality["filtered"]),
        "visual_used": bool(images),
        "ocr_used": sess.get("kind") in {"scanned-pdf", "image"},
        "scores": scores,
        "quality": {
            "eligible": True,
            "gate_version": quality_gate.GATE_VERSION,
            "filtered_count": len(quality["filtered"]),
            "warning_count": len(quality["warnings"]),
        },
    }


# ---------------------------------------------------------------- 改稿工作台（v2.1）
# 后端只做三件事：把模型想改的东西摆成「原文→新文」的补丁、把用户勾选的补丁写进
# 新版本、写完立刻重评报差。协议本体在 scripts/patch_protocol.py，快照在
# scripts/version_store.py，对话逻辑在 scripts/chat_engine.py——这里不重复实现规则。
#
# 为什么不把版本链放浏览器：版本是不可变全文快照，靠的是服务端文件；放 localStorage
# 一份简历就能把 5MB 配额撑爆，而且刷新即丢、换设备即丢。

CHATS: dict[str, dict] = {}
CHAT_TTL = 3600          # 一小时没人动就回收（内存里只有会话指针，正文在版本库里）
CHAT_MAX = 200           # 兜底上限，防止有人刷爆内存


def _chat_store() -> "version_store.VersionStore":
    root = os.environ.get("CHAT_STORE_DIR") or str(REPORTS / "versions")
    return version_store.VersionStore(Path(root))


def _chat_gc() -> None:
    now = time.time()
    for key, item in list(CHATS.items()):
        if now - item["created"] > CHAT_TTL:
            CHATS.pop(key, None)
    # 超上限时丢最早的（只丢指针，磁盘上的版本仍然 downloadable）
    if len(CHATS) > CHAT_MAX:
        for key, _ in sorted(CHATS.items(), key=lambda kv: kv[1]["created"])[: len(CHATS) - CHAT_MAX]:
            CHATS.pop(key, None)


def _chat_get(payload: dict) -> dict | None:
    _chat_gc()
    chat_id = (payload.get("chat_id") or "").strip()
    return CHATS.get(chat_id) if chat_id else None


def _patch_public(p: "patch_protocol.Patch") -> dict:
    return {
        "id": p.id,
        "quote": p.quote,
        "new_text": p.new_text,
        "why": p.why,
        "fact_delta": p.fact_delta,
        "needs_user_confirm": p.needs_user_confirm,
        "category": p.category,     # 代码算的，不采信模型自报（见 patch_protocol.category_of）
        "problems": p.problems,     # 软守卫提示（权属升级、删行等）
    }


def api_chat_start(payload: dict) -> dict:
    """开一条版本链 + 一个对话会话。

    没有 Key 也开：那是「规则模式」——自己改正文、系统按同一套规则重评，
    但不会逐句生成改写（那需要模型）。有 Key 才是原来的模型模式。
    """
    api_key = (payload.get("api_key") or "").strip()
    cfg = None
    if api_key:
        try:
            cfg = run_eval.config_from_request(
                api_key,
                base_url=(payload.get("base_url") or ""),
                model=(payload.get("model") or ""),
            )
        except run_eval.LLMError as exc:
            return {"ok": False, "code": exc.code, "error": exc.message, "retryable": False}

    text = (payload.get("text") or "").strip()
    name = (payload.get("name") or "").strip()[:80]
    sid = (payload.get("session_id") or "").strip()
    if not text and sid:
        with LOCK:
            sess = SESSIONS.get(sid)
        if sess:
            text = sess.get("text") or ""
            name = name or sess.get("name", "")
    if len(text) < 120:
        return {
            "ok": False,
            "code": "CHAT_NO_TEXT",
            "error": "简历正文太短（少于 120 字）。先上传或粘贴完整简历再来改稿。",
        }

    job = (payload.get("job") or "").strip()[:120] or "未提供（按简历里的求职意向推断）"
    jd = (payload.get("jd") or "").strip()[:6000]
    try:
        store = _chat_store()
        doc = store.create(text, source="upload", meta={"name": name, "job": job})
    except version_store.VersionError as exc:
        return {"ok": False, "code": "CHAT_STORE", "error": str(exc)}

    # 从评审页带报告过来：直接把那份评审存成 v1 的分数（同一把尺子、同一份结果），
    # 不再后台重评一遍——省一次调用，也避免「报告 72 分、工作台又评出 68」的口径打架。
    carried_review = False
    review_id = (payload.get("review_id") or "").strip()
    if review_id and _valid_review_id(review_id):
        entry = _history_find(review_id)
        paths = _report_paths(entry) if entry else None
        if paths and paths[".json"].exists():
            try:
                review_doc = json.loads(paths[".json"].read_text(encoding="utf-8"))
                store.save_review(doc["doc_id"], doc["version"], review_doc)
                carried_review = True
            except Exception:  # noqa: BLE001  报告带不过去就退回后台评分，不挡开台
                carried_review = False

    # 行业：交接报告里带过来的优先（评审时用的就是它），其次看这次请求传的。
    industry = ""
    try:
        carried = store.load_review(doc["doc_id"], doc["version"]) or {}
        industry = (carried.get("industry") or "").strip().lower()[:32]
    except Exception:  # noqa: BLE001
        industry = ""
    industry = industry or (payload.get("industry") or "").strip().lower()[:32]

    chat = chat_engine.ChatSession(
        store, doc["doc_id"], job=job, jd=jd, config=cfg,
        prompt_version=run_eval.DEFAULT_PROMPT_VERSION,
        industry=industry,
    )
    chat_id = uuid.uuid4().hex[:16]
    CHATS[chat_id] = {"chat": chat, "store": store, "created": time.time(), "name": name}

    # 没有基线分，后面「62 → 74」这种对比就没有意义。放在后台线程里评，
    # 不挡用户开始聊天；评完 /api/chat/versions 会自然带出分数。
    # （报告已带过来时 v1 已有分数，不再重评。）
    if not carried_review and not store.load_review(doc["doc_id"], doc["version"]):
        if cfg is None:
            # 规则打分是毫秒级的，没必要丢后台：开台就能看到 v1 分数，
            # 否则「改完重评」第一次没有基准分可比。
            try:
                _score_version(chat, store, doc["version"])
            except Exception:  # noqa: BLE001  打不出分也不能挡住开台
                traceback.print_exc()
        else:
            threading.Thread(
                target=_score_in_background, args=(chat, store, doc["version"]), daemon=True
            ).start()

    versions = api_chat_versions({"chat_id": chat_id}).get("versions", [])
    cur = next((v for v in versions if v.get("version") == doc["version"]), {})
    return {
        "ok": True,
        "chat_id": chat_id,
        "doc_id": doc["doc_id"],
        "version": doc["version"],
        "chars": doc["chars"],
        "name": name,
        "mode": "model" if cfg is not None else "rules",
        "retention": RETENTION,
        "retention_notice": RETENTION_NOTICE,
        "rubric": run_eval.DEFAULT_PROMPT_VERSION,
        "carried_review": carried_review,
        # 开台就把当前版分数摊在顶层：原来只在 versions[0] 里有，
        # 客户端读 r.score 拿到 null，界面先显示「暂无分数」再跳。
        "score": cur.get("score"),
        "verdict": cur.get("verdict"),
        # JD 覆盖度（命中/缺口）：开台就能把「这岗要什么、你写了什么」摆出来，
        # 不用等用户先点一次「按 JD 出改写」。
        "keywords": jd_keywords.compare(jd, text) if jd else None,
        "versions": versions,
    }


def api_chat_send(payload: dict) -> dict:
    """一轮对话：只返回补丁，一个字都不写进简历。"""
    item = _chat_get(payload)
    if not item:
        return {"ok": False, "code": "CHAT_EXPIRED",
                "error": "会话已过期（服务重启或超过一小时会清空），重新上传简历再开。"}
    message = (payload.get("message") or "").strip()[:2000]
    if not message:
        return {"ok": False, "code": "CHAT_EMPTY", "error": "先说一句要改什么。"}
    chat = item["chat"]
    try:
        out = chat.send(message)
    except run_eval.LLMError as exc:
        return {"ok": False, "code": exc.code, "error": exc.message, "retryable": exc.retryable}
    out["patches"] = [_patch_public(p) for p in chat.patches]
    out["retention"] = RETENTION
    # 补丁留在会话里：刷新页面后还能接着采用，不能只活在那个标签页的内存里
    item["patches"] = out["patches"]
    item["patches_message"] = message
    return out


def api_chat_pending(payload: dict) -> dict:
    """上一次对话还没处理的补丁。刷新页面 / 换标签页后用它把卡片接回来。"""
    item = _chat_get(payload)
    if not item:
        return {"ok": False, "code": "CHAT_EXPIRED", "error": "会话已过期，重新上传简历再开。"}
    return {
        "ok": True,
        "patches": item.get("patches") or [],
        "message": item.get("patches_message") or "",
        "retention": RETENTION,
    }


def api_chat_apply(payload: dict) -> dict:
    """把勾选的补丁写进新版本，然后重评、报差。越改越差必须当场说。"""
    item = _chat_get(payload)
    if not item:
        return {"ok": False, "code": "CHAT_EXPIRED",
                "error": "会话已过期，重新上传简历再开。"}
    ids = payload.get("patch_ids") or []
    if not isinstance(ids, list):
        ids = []
    fills = payload.get("fills") or {}
    if not isinstance(fills, dict):
        fills = {}
    chat = item["chat"]
    try:
        out = chat.apply([str(i) for i in ids], {str(k): str(v) for k, v in fills.items()})
    except run_eval.LLMError as exc:
        return {"ok": False, "code": exc.code, "error": exc.message, "retryable": exc.retryable}
    except version_store.VersionError as exc:
        return {"ok": False, "code": "CHAT_VERSION", "error": str(exc)}
    if out.get("ok"):
        # 把 chat_engine 的嵌套结构摊平：前端只关心 before/score/delta/advice 四个数，
        # 让它去穿 review.score 与 compare.score.delta 两层，早晚会有人读错一层。
        rev = out.get("review") or {}
        cmp_ = out.get("compare") or {}
        score_block = cmp_.get("score") or {}
        out["score"] = rev.get("score")
        out["verdict"] = rev.get("verdict")
        out["before"] = score_block.get("before")
        out["delta"] = score_block.get("delta")
        out["versions"] = api_chat_versions({"chat_id": payload.get("chat_id")}).get("versions", [])
        out["retention"] = RETENTION
    return out


def api_chat_edit(payload: dict) -> dict:
    """整篇替换正文 → 存成新版本 → 立刻重评并报差（无 Key 模式的主要改法）。

    为什么不走补丁：补丁要求「原文 → 新文」逐字对得上，用户手改的段落
    常常连带改了标点，硬套会被守卫全部拒掉。整篇替换把「用户自己负责改，
    系统负责打分和报差」这条边界摆明。
    """
    item = _chat_get(payload)
    if not item:
        return {"ok": False, "code": "CHAT_EXPIRED", "error": "会话已过期，重新上传简历再开。"}
    text = (payload.get("text") or "").strip()
    if not text:
        return {"ok": False, "code": "CHAT_EMPTY_TEXT", "error": "正文是空的，什么都没存。"}
    if len(text) < 120:
        return {"ok": False, "code": "CHAT_NO_TEXT",
                "error": "改完只剩不到 120 字，看起来是贴错框了。确认后再存一次。"}
    if len(text) > 40000:
        return {"ok": False, "code": "CHAT_TOO_LONG", "error": "正文超过 4 万字，超出简历的范围。"}
    chat, store = item["chat"], item["store"]
    prev = store.latest(chat.doc_id)
    if _same_text(text, prev.get("text") or ""):
        return {"ok": False, "code": "CHAT_UNCHANGED", "error": "内容和当前版一样，不用存新版本。"}
    try:
        record = store.append(
            chat.doc_id, text, parent=prev["version"], source="manual",
            meta={"name": prev.get("name", ""), "chars": len(text)},
        )
    except version_store.VersionError as exc:
        return {"ok": False, "code": "CHAT_VERSION", "error": str(exc)}
    try:
        out = chat._rereview(record, prev, text)
    except run_eval.LLMError as exc:
        return {"ok": False, "code": exc.code, "error": exc.message, "retryable": exc.retryable}
    if not out.get("review", {}).get("ok") and out.get("review", {}).get("code"):
        # 新版本没通过门禁：版本已经存了，但分数不可信，必须原样说
        out["versions"] = api_chat_versions({"chat_id": payload.get("chat_id")}).get("versions", [])
        return out
    rev = out.get("review") or {}
    cmp_ = out.get("compare") or {}
    score_block = cmp_.get("score") or {}
    out["ok"] = True
    out["version"] = record["version"]
    out["score"] = rev.get("score")
    out["verdict"] = rev.get("verdict")
    out["before"] = score_block.get("before")
    out["delta"] = score_block.get("delta")
    out["mode"] = "model" if chat.config is not None else "rules"
    out["versions"] = api_chat_versions({"chat_id": payload.get("chat_id")}).get("versions", [])
    out["retention"] = RETENTION
    return out


def api_chat_undo(payload: dict) -> dict:
    item = _chat_get(payload)
    if not item:
        return {"ok": False, "code": "CHAT_EXPIRED", "error": "会话已过期，重新上传简历再开。"}
    try:
        out = item["chat"].undo()
    except version_store.VersionError as exc:
        return {"ok": False, "code": "CHAT_UNDO", "error": str(exc)}
    out["versions"] = api_chat_versions({"chat_id": payload.get("chat_id")}).get("versions", [])
    return out


def _chat_outcome(chat, out: dict, chat_id: str) -> dict:
    """把 chat_engine 的嵌套结果摊平成前端要的字段，并补上版本时间线。"""
    out["versions"] = api_chat_versions({"chat_id": chat_id}).get("versions", [])
    rev = out.get("review") or {}
    if rev:
        cmp_ = out.get("compare") or {}
        score_block = cmp_.get("score") or {}
        out["score"] = rev.get("score")
        out["verdict"] = rev.get("verdict")
        out["before"] = score_block.get("before")
        out["delta"] = score_block.get("delta")
    out["mode"] = "model" if chat.config is not None else "rules"
    out["retention"] = RETENTION
    return out


def api_chat_jd(payload: dict) -> dict:
    """换目标岗位 JD：不改简历、新增版本，但分数当场重算。"""
    item = _chat_get(payload)
    if not item:
        return {"ok": False, "code": "CHAT_EXPIRED", "error": "会话已过期，重新上传简历再开。"}
    try:
        return item["chat"].set_jd(payload.get("jd") or "")
    except run_eval.LLMError as exc:
        return {"ok": False, "code": exc.code, "error": exc.message, "retryable": exc.retryable}
    except quality_gate.QualityGateError as exc:
        return {"ok": False, "code": exc.code, "error": str(exc), "details": exc.public_details()}


def api_chat_tailor(payload: dict) -> dict:
    """按 JD 出定向改写（有 Key）或缺口清单（无 Key）。不落版本，等用户勾选。"""
    item = _chat_get(payload)
    if not item:
        return {"ok": False, "code": "CHAT_EXPIRED", "error": "会话已过期，重新上传简历再开。"}
    try:
        return item["chat"].tailor(payload.get("jd") if "jd" in payload else None)
    except run_eval.LLMError as exc:
        return {"ok": False, "code": exc.code, "error": exc.message, "retryable": exc.retryable}
    except quality_gate.QualityGateError as exc:
        return {"ok": False, "code": exc.code, "error": str(exc), "details": exc.public_details()}


def api_chat_tailor_apply(payload: dict) -> dict:
    item = _chat_get(payload)
    if not item:
        return {"ok": False, "code": "CHAT_EXPIRED", "error": "会话已过期，重新上传简历再开。"}
    chat = item["chat"]
    ids = payload.get("change_ids") or []
    if not isinstance(ids, list):
        ids = []
    fills = payload.get("fills") or {}
    if not isinstance(fills, dict):
        fills = {}
    try:
        out = chat.apply_tailor([str(i) for i in ids], {str(k): str(v) for k, v in fills.items()})
    except run_eval.LLMError as exc:
        return {"ok": False, "code": exc.code, "error": exc.message, "retryable": exc.retryable}
    except version_store.VersionError as exc:
        return {"ok": False, "code": "CHAT_VERSION", "error": str(exc)}
    if out.get("ok"):
        return _chat_outcome(chat, out, payload.get("chat_id"))
    return out


def api_chat_restore(payload: dict) -> dict:
    """回到历史版本：追加新版本，不销毁历史。"""
    item = _chat_get(payload)
    if not item:
        return {"ok": False, "code": "CHAT_EXPIRED", "error": "会话已过期，重新上传简历再开。"}
    try:
        version = int(payload.get("version"))
    except (TypeError, ValueError):
        return {"ok": False, "code": "BAD_VERSION", "error": "要回到哪一版？版本号不对。"}
    try:
        out = item["chat"].restore(version)
    except run_eval.LLMError as exc:
        return {"ok": False, "code": exc.code, "error": exc.message, "retryable": exc.retryable}
    except version_store.VersionError as exc:
        return {"ok": False, "code": "CHAT_VERSION", "error": str(exc)}
    if out.get("ok"):
        return _chat_outcome(item["chat"], out, payload.get("chat_id"))
    return out


def chat_export(chat_id: str, version: str = "", kind: str = "md") -> tuple[bytes, str, str]:
    """导出某一版简历正文。返回 (data, filename, content_type)；失败抛 ValueError。"""
    import resume_docx

    item = _chat_get({"chat_id": chat_id})
    if not item:
        raise ValueError("会话已过期，重新上传简历再开。")
    chat, store = item["chat"], item["store"]
    versions = [r["version"] for r in store.list(chat.doc_id)]
    try:
        ver = int(version) if str(version).strip() else chat.current()["version"]
    except ValueError:
        raise ValueError("版本号不对。") from None
    if ver not in versions:
        raise ValueError(f"没有 v{ver} 这一版。")
    text = store.get(chat.doc_id, ver)["text"]
    name = (store.get(chat.doc_id, ver).get("name") or "").strip() or "简历"
    name = re.sub(r'[\\/:*?"<>|\s]+', "-", name)[:40] or "简历"
    if kind == "docx":
        import tempfile
        tmp = Path(tempfile.mkdtemp(prefix="chat-export-")) / "resume.docx"
        resume_docx.write_resume_docx(text, tmp, title=name)
        data = tmp.read_bytes()
        try:
            tmp.unlink()
            tmp.parent.rmdir()
        except OSError:
            pass
        return (data, f"{name}-定向版-v{ver}.docx",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    body = f"# {name} · 定向版 v{ver}\n\n{text}\n"
    return (body.encode("utf-8"), f"{name}-定向版-v{ver}.md",
            "text/markdown; charset=utf-8")


def api_jd_fetch(payload: dict) -> dict:
    """抓招聘链接正文。所有拦截理由都原样回给用户，不写成"抓取失败"。"""
    try:
        return jd_fetch.fetch(payload.get("url") or "")
    except jd_fetch.JDFetchError as exc:
        return {"ok": False, "code": exc.code, "error": exc.message}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "code": "JD_FETCH_FAIL", "error": f"抓取失败：{exc}"}


def _same_text(a: str, b: str) -> bool:
    """判断「用户其实没改」。

    只看正文是不是同一段话，不管换行与行尾空白：Windows 的 textarea 交上来是 CRLF、
    行尾还可能多一个空格，逐字比会把「没改」判成「改了」，于是点一次保存就凭空多出
    一个内容一模一样的版本，时间线上全是 v2/v3/v4 却看不出差别。
    """

    def norm(s: str) -> str:
        s = (s or "").replace("\r\n", "\n").replace("\r", "\n")
        return "\n".join(line.rstrip() for line in s.split("\n")).strip()

    return norm(a) == norm(b)


def api_chat_versions(payload: dict) -> dict:
    """版本时间线。分数来自已存的评审结果；没评过就是 None，不许拿 0 冒充。"""
    item = _chat_get(payload)
    if not item:
        return {"ok": False, "code": "CHAT_EXPIRED", "error": "会话已过期，重新上传简历再开。"}
    chat, store = item["chat"], item["store"]
    rows = []
    latest = chat.current()["version"]
    for rec in store.list(chat.doc_id):
        rev = store.load_review(chat.doc_id, rec["version"]) or {}
        rows.append({
            "version": rec["version"],
            "parent": rec.get("parent"),
            "source": rec.get("source"),
            "chars": rec.get("chars"),
            "created_at": rec.get("created_at"),
            "score": rev.get("overall_score"),
            "verdict": rev.get("verdict"),
            "current": rec["version"] == latest,
        })
    return {"ok": True, "doc_id": chat.doc_id, "versions": rows}


def api_chat_text(payload: dict) -> dict:
    item = _chat_get(payload)
    if not item:
        return {"ok": False, "code": "CHAT_EXPIRED", "error": "会话已过期，重新上传简历再开。"}
    chat, store = item["chat"], item["store"]
    try:
        version = int(payload.get("version") or chat.current()["version"])
    except (TypeError, ValueError):
        version = chat.current()["version"]
    try:
        rec = store.get(chat.doc_id, version)
    except version_store.VersionError as exc:
        return {"ok": False, "code": "CHAT_VERSION", "error": str(exc)}
    rev = store.load_review(chat.doc_id, version) or {}
    return {
        "ok": True,
        "version": version,
        "text": rec["text"],
        "score": rev.get("overall_score"),
        "verdict": rev.get("verdict"),
        "applied_patch_ids": rec.get("applied_patch_ids") or [],
        "fills": rec.get("fills") or {},
    }


def _score_version(chat: "chat_engine.ChatSession", store, version: int) -> dict:
    """给某个版本打一次分并存档。已存过就直接返回（不重复花钱）。

    没有 config（访客没填 Key）时用规则引擎打分：同一套 rubric、同一套阈值，
    只是不给逐句改写。这样「无 Key 也能改，并且分数立刻跟着变」才成立。
    """
    rev = store.load_review(chat.doc_id, version)
    if rev:
        return {"ok": True, "cached": True, "version": version,
                "score": rev.get("overall_score"), "verdict": rev.get("verdict")}
    rec = store.get(chat.doc_id, version)
    if chat.config is None:
        doc, quality = local_engine.review_text(
            rec["text"], chat.job, chat.jd, industry=chat.industry
        )
        scores = [doc.get("overall_score")]
    else:
        case = {"job_target": chat.job or "未提供", "jd": chat.jd or "（未提供 JD）",
                "industry": chat.industry}
        prompt = run_eval.build_prompt(rec["text"], case, run_eval.DEFAULT_PROMPT_VERSION)
        doc, scores, quality = review_mod.run_reviews(
            prompt, [], 1, resume=rec["text"], config=chat.config,
            industry=chat.industry,
        )
    store.save_review(chat.doc_id, version, quality["doc"])
    store.update_meta(chat.doc_id, version, score=quality["doc"].get("overall_score"),
                      verdict=quality["doc"].get("verdict"),
                      engine="llm" if chat.config is not None else "local-rules")
    return {"ok": True, "cached": False, "version": version,
            "score": scores[0] if scores else quality["doc"].get("overall_score"),
            "verdict": quality["doc"].get("verdict"),
            "engine": "llm" if chat.config is not None else "local-rules"}


def _score_in_background(chat, store, version: int) -> None:
    """后台给 v1 打分：不先拦着用户聊天，但没基准分就比不了分差。"""
    try:
        _score_version(chat, store, version)
    except Exception:  # noqa: BLE001　后台线程不能把异常扔到主线程
        traceback.print_exc()


def _score_current(payload: dict) -> dict:
    item = _chat_get(payload)
    if not item:
        return {"ok": False, "code": "CHAT_EXPIRED", "error": "会话已过期，重新上传简历再开。"}
    chat, store = item["chat"], item["store"]
    try:
        version = int(payload.get("version") or chat.current()["version"])
    except (TypeError, ValueError):
        version = chat.current()["version"]
    try:
        return _score_version(chat, store, version)
    except run_eval.LLMError as exc:
        return {"ok": False, "code": exc.code, "error": exc.message, "retryable": exc.retryable}
    except quality_gate.QualityGateError as exc:
        return {"ok": False, "code": exc.code, "error": str(exc), "details": exc.public_details()}


def api_chat_score(payload: dict) -> dict:
    return _score_current(payload)


# ---------------------------------------------------------------- 只读接口
_METRICS_CACHE: dict = {"at": 0.0, "data": None}
METRICS_TTL = 60.0   # 秒：数据集/标注是文件，变了最多一分钟才反映到页面


def _request_metrics() -> dict:
    """§3.7.4 的聚合量。只累加计数与耗时，绝不存正文/文件名/key/IP/review_id。"""
    with METRICS_LOCK:
        total = METRICS["requests_total"]
        ok = METRICS["review_ok"]
        failed = METRICS["review_failed"]
        refusal = METRICS["refusal"]
        lat = list(METRICS["latencies"])
        engines = dict(METRICS["engines"])
        stages = {k: list(v) for k, v in METRICS["stage_ms"].items()}
    # token 只在模型模式累加，规则引擎天然是 0；这里给 None 而不是 0，
    # 免得把「没调过模型」画成「调了很多次但没花钱」。
    try:
        import run_eval
        tokens = run_eval.usage_snapshot()
        tokens = tokens if tokens.get("calls") else None
    except Exception:                                  # noqa: BLE001
        tokens = None
    return {
        "requests_total": total,
        "review_ok": ok,
        "review_failed": failed,
        # 没有请求时给 None：0% 失败率会被读成「从来没失败过」
        "fail_rate": round(failed / total, 3) if total else None,
        "refusal_rate": round(refusal / total, 3) if total else None,
        "latency_ms": {
            "p50": _pct(lat, 50), "p90": _pct(lat, 90),
            "p95": _pct(lat, 95), "max": max(lat) if lat else None,
        },
        # 四阶段各自耗时，顺序固定（跟页面文案同序），没样本的阶段给 None
        "stage_ms": {
            stage: {"p50": _pct(stages.get(stage) or [], 50),
                    "p95": _pct(stages.get(stage) or [], 95),
                    "n": len(stages.get(stage) or [])}
            for stage in STAGE_LABEL
        },
        "tokens": tokens,
        "engines": engines,
        "uptime_s": int(time.time() - STARTED_AT),
        "window": "本次进程（服务重启清零）",
    }


def api_metrics() -> dict:
    """当前「这套评分到底准不准」的状态，给页面顶部那行小字用。

    为什么页面上必须有它：一份报告写着 78 分，用户默认会当成「准的」。
    实际上现在只有 8 份样本、0 名独立标注者，分数还没有被验证过。
    与其在文档里写免责声明（没人看），不如把状态直接显示在产品里。
    """
    now = time.time()
    if _METRICS_CACHE["data"] is not None and now - _METRICS_CACHE["at"] < METRICS_TTL:
        cached = _METRICS_CACHE["data"]
        # 请求量每来一次就变，不能跟着 60 秒缓存走
        data = dict(cached)
        data["requests"] = _request_metrics()
        return data
    try:
        import benchmark
    except ImportError:
        data = {"ok": False, "error": "缺少 scripts/benchmark.py"}
    else:
        try:
            st = benchmark.state()
        except Exception as exc:                      # 状态接口不许把站点带崩
            data = {"ok": False, "error": f"读取指标失败：{exc}"}
        else:
            m = st.get("metrics") or {}
            data = {
                "ok": True,
                "ready": st["ready"],
                "reasons": st["reasons"],
                "counts": st["counts"],
                "thresholds": st["thresholds"],
                "checked_at": st["checked_at"],
                # 未就绪时这里全是 None：给 0 会被前端画成「误差 0，完美」
                "metrics": {
                    "n": m.get("n"),
                    "mae": m.get("mae"),
                    "mae_ci95": m.get("mae_ci95"),
                    "pearson": m.get("pearson"),
                    "spearman": m.get("spearman"),
                    "kappa_verdict": m.get("kappa_verdict"),
                    "qwk": m.get("qwk"),
                    "within5": m.get("within5"),
                    "within10": m.get("within10"),
                },
                "closure": _closure_summary(),
            }
    _METRICS_CACHE["at"] = now
    _METRICS_CACHE["data"] = data
    data = dict(data)
    data["requests"] = _request_metrics()
    return data


def _closure_summary() -> dict:
    """改稿闭环落实率：同理，算不出来就 None + 原因，不填 0。

    与 benchmark 的区别：那个衡量「分数准不准」，这个衡量「建议有没有被用起来」。
    两个都是可信度的一部分，但一个是模型对不对，一个是产品有没有用。
    """
    try:
        import closure
    except ImportError:
        return {"status": "unavailable", "reason": "缺少 scripts/closure.py"}
    try:
        return closure.summarize(closure.collect(REPORTS))
    except Exception as exc:                          # 汇总失败不许把站点带崩
        return {"status": "unavailable", "reason": f"读取落实率失败：{exc}"}


def api_history(limit: int = 12) -> dict:
    """只返回摘要，不返回简历正文；每项用 review_id 关联自己的报告与预览。"""
    items = [_history_public(r) for r in _history_load()["reviews"]]
    items = [it for it in items if it["has_report"]]
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    out = {"ok": True, "items": items[:limit], "retention": RETENTION}
    if RETENTION_NOTICE:
        out["notice"] = RETENTION_NOTICE
    return out


def api_report(review_id: str) -> dict:
    """按 review_id 读取一份历史报告及其自己的脱敏原文。"""
    if not _valid_review_id(review_id):
        return {"ok": False, "error": "记录 ID 不对"}
    entry = _history_find(review_id)
    if not entry:
        return {"ok": False, "error": "找不到这份记录"}
    paths = _report_paths(entry)
    if not paths or not paths[".md"].exists():
        return {"ok": False, "error": "找不到这份报告文件"}
    doc = {}
    if paths[".json"].exists():
        try:
            doc = json.loads(paths[".json"].read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            doc = {}
    resume = paths[".txt"].read_text(encoding="utf-8") if paths[".txt"].exists() else ""
    try:
        block = review_mod.paste_md(doc, resume) if doc else ""
    except Exception:  # noqa: BLE001
        block = ""
    return {
        "ok": True,
        "review_id": entry["review_id"],
        "name": entry.get("name") or entry.get("file_stem") or "未命名",
        "report": paths[".md"].read_text(encoding="utf-8"),
        "paste": block,
        "resume_text": resume[:MAX_PREVIEW_TEXT],
        "resume_available": bool(resume),
        "text_truncated": len(resume) > MAX_PREVIEW_TEXT,
        "preview": resume[:600],
        "score": doc.get("overall_score", entry.get("score")),
        "verdict": doc.get("verdict", entry.get("verdict")),
        "gates": {
            "hr": bool((doc.get("gate_hr") or {}).get("pass")),
            "interview": bool((doc.get("gate_interview") or {}).get("pass")),
        },
        "format": (doc.get("format_review") or {}).get("verdict"),
        "format_label": review_mod._format_badge(doc.get("format_review") or {}),
        "format_known": _format_known(doc),
        "delta": None,
        "prev": None,
        "errors": [],
        "warnings": [],
        "historical": True,
        "legacy": bool(entry.get("legacy")),
        "legacy_runs": entry.get("legacy_runs"),
        "created_at": entry.get("created_at"),
        "job": entry.get("job") or "",
    }


def api_delete_report(review_id: str) -> dict:
    """按 review_id 删除一份报告的全部落盘文件与历史摘要。"""
    if not _valid_review_id(review_id):
        return {"ok": False, "error": "记录 ID 不对", "_status": 400}
    entry = _history_find(review_id)
    if not entry:
        return {"ok": False, "error": "找不到这份记录", "_status": 404}
    paths = _report_paths(entry)
    if not paths:
        return {"ok": False, "error": "报告路径异常", "_status": 500}

    removed: list[str] = []
    for ext in (".md", ".json", ".txt", ".docx", ".raw.txt", ".retry.txt", ".meta.json"):
        f = paths[ext]
        if f.exists():
            try:
                f.unlink()
                removed.append(f.name)
            except OSError as exc:
                return {"ok": False, "error": f"删除失败：{exc}", "_status": 500}
    try:
        had_history = _history_remove(review_id)
    except OSError as exc:
        return {
            "ok": False,
            "error": f"报告文件已删除，但历史摘要清理失败：{exc}",
            "_status": 500,
        }
    if not removed and not had_history:
        return {"ok": False, "error": "找不到这份记录", "_status": 404}
    return {
        "ok": True,
        "review_id": review_id,
        "name": entry.get("name") or entry.get("file_stem") or "",
        "removed": removed,
        "history_removed": had_history,
    }


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = f"ResumeReview/{APP_VERSION}"

    def version_string(self) -> str:  # 响应头只能是 latin-1，别让版本号里的怪字符把接口打死
        return self.server_version.encode("latin-1", "replace").decode("latin-1")

    def log_message(self, fmt, *args):  # 静音默认访问日志
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    # ---- SSE（M7）----
    def _raw(self, text: str) -> bool:
        """写一段原始字节。返回 False 表示客户端已经走了（别把异常抛给主循环）。"""
        try:
            self.wfile.write(text.encode("utf-8"))
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionResetError, OSError):
            return False

    def _sse_write(self, event: str, data: dict) -> bool:
        return self._raw(f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n")

    def _sse(self) -> None:
        """四阶段进度流。约定见 prd-v2 §3.7.3：

        - 顺序严格 1→2→3→4，`done`/`error` 只有一个且必达；
        - **每次连接都从头补发**：`stage` 按名字幂等（同名只认最后一次），
          `elapsed_ms` 是「距任务开始」的绝对毫秒而不是增量，重放既不会
          重复计时也不会让前端把秒数累加（重连、EventSource 自动重试都安全）；
        - 心跳每 15 秒 `: ping`，防止反代把空闲连接掐掉。
        """
        from urllib.parse import parse_qs, urlparse

        q = parse_qs(urlparse(self.path).query)
        job_id = (q.get("job_id") or [""])[0]
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")   # nginx 默认会缓冲整条流
            self.end_headers()
        except OSError:
            return

        if not job_id:
            self._sse_write("error", {"ok": False, "code": "SSE_JOB_NOT_FOUND",
                                      "message": "缺少 job_id"})
            return
        job = _job_get(job_id)
        if not job:
            self._sse_write("error", {"ok": False, "code": "SSE_JOB_NOT_FOUND",
                                      "message": "任务不存在或已过期，请重试"})
            return

        with JOBS_LOCK:
            # 从头补发全部 stage：同名幂等 + elapsed_ms 是绝对值，重放无害，
            # 换来的是「连上就能看到已经过了几段」而不是从半截开始
            idx = 0
        last_ping = time.time()

        while True:
            job = _job_get(job_id)
            if not job:
                self._sse_write("error", {"ok": False, "code": "SSE_JOB_EXPIRED",
                                          "message": "任务已过期（服务重启会清空任务），请重试"})
                return
            with JOBS_LOCK:
                pending = list(job["events"][idx:])
                final = job["final"]
            for ev in pending:
                if not self._sse_write("stage", ev):
                    return
                idx += 1
            if final is not None:
                self._sse_write("done" if final.get("ok") else "error", final)
                return
            if time.time() - last_ping > 15:
                if not self._raw(": ping\n\n"):
                    return
                last_ping = time.time()
            time.sleep(0.2)

    def do_GET(self):  # noqa: N802
        # self.path 含查询串（"/chat?chat_id=…"）。精确匹配必须只看路径部分，
        # 否则带参数的页面一律 404 —— 这个坑真踩过：工作台想按 chat_id 恢复会话时打不开。
        route = self.path.split("?", 1)[0]
        if route in ("/", "/index.html"):
            # 不要把 index.html 直接 read_bytes：页脚/品牌区的版本号要在响应时注入
            self._send(200, _page_html("index.html"), "text/html; charset=utf-8")
        elif route in ("/chat", "/chat.html"):
            page = WEB / "chat.html"
            if not page.exists():
                self._send(404, b"chat.html not found", "text/plain; charset=utf-8")
            else:
                self._send(200, _page_html("chat.html"), "text/html; charset=utf-8")
        elif route == "/rules":
            self._send(200, rules_page.render().encode("utf-8"), "text/html; charset=utf-8")
        elif route == "/privacy":
            self._send(200, info_pages.render_privacy().encode("utf-8"),
                       "text/html; charset=utf-8")
        elif route == "/changelog":
            self._send(200, info_pages.render_changelog().encode("utf-8"),
                       "text/html; charset=utf-8")
        elif route == "/api/health":
            self._json({
                "ok": True,
                "mock": MOCK,
                "version": APP_VERSION,
                # 模型名只是"不填模型时用哪个"的默认值，不是"用站长的戏"：
                # 访客没填 key 时不会调这个模型，而是走规则引擎。
                "default_model": os.environ.get("DSH_LLM_MODEL", "deepseek-chat"),
                "default_base_url": os.environ.get("DSH_LLM_BASE_URL", run_eval.DEFAULT_BASE_URL),
                "requires_user_key": not MOCK,      # 网页永远不代用服务器的 key
                "engines": ["llm", "local-rules"],
                "modes": ["llm", "local"],          # 页面上两个按键选项，由使用者自己点
                "key_check": "/api/key/check",      # 先验证 key 再评审，省等 40 秒
                "rubric_version": run_eval.DEFAULT_PROMPT_VERSION,
                # 字数门槛：页面预检与提示语都从这里取，避免
                # 「页面说要 80 字、规则页写 40」这种自相矛盾。
                "thin": rubric.thin(),
                # 正文长度上限：页面预检、接口报错文案、门禁的页数上限同一个源
                "limits": rubric.limits(),
                # 行业下拉的选项由配置生成：页面不写死行业名，加了新行业只需改 yaml。
                "industries": [
                    {"key": k, "label": lb, "emphasis": em}
                    for k, lb, em in rubric.list_industries()
                ],
                "allow_local_base": os.environ.get("DSH_LLM_ALLOW_LOCAL") == "1",
                # 保留策略：local=重启还在；ephemeral=只活在当前进程，重启即清空。
                # 前端据此改三处文案，不能让它「看起来有历史」。
                "retention": RETENTION,
                "retention_notice": RETENTION_NOTICE,
                # 前端先探测这里：没有 sse 就走旧的同步接口（老前端不需要改）。
                "sse": SSE_ENABLED,
            })
        elif self.path == "/api/metrics":
            self._json(api_metrics())
        elif self.path.startswith("/api/chat/pending"):
            from urllib.parse import parse_qs, urlparse

            q = parse_qs(urlparse(self.path).query)
            self._json(api_chat_pending({"chat_id": (q.get("chat_id") or [""])[0]}))
        elif self.path.startswith("/api/chat/versions"):
            from urllib.parse import parse_qs, urlparse

            q = parse_qs(urlparse(self.path).query)
            self._json(api_chat_versions({"chat_id": (q.get("chat_id") or [""])[0]}))
        elif self.path.startswith("/api/chat/text"):
            from urllib.parse import parse_qs, urlparse

            q = parse_qs(urlparse(self.path).query)
            self._json(api_chat_text({
                "chat_id": (q.get("chat_id") or [""])[0],
                "version": (q.get("version") or [""])[0],
            }))
        elif self.path.startswith("/api/chat/export"):
            from urllib.parse import parse_qs, quote, urlparse

            q = parse_qs(urlparse(self.path).query)
            kind = (q.get("kind") or ["md"])[0]
            if kind not in {"md", "docx"}:
                kind = "md"
            try:
                data, name, ctype = chat_export(
                    (q.get("chat_id") or [""])[0],
                    (q.get("version") or [""])[0],
                    kind,
                )
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Disposition",
                             f"attachment; filename*=UTF-8''{quote(name)}")
            self.end_headers()
            self.wfile.write(data)
        elif self.path.startswith("/api/download"):
            self._download()
        elif self.path.startswith("/api/review/stream"):
            self._sse()
        elif self.path.startswith("/api/history"):
            self._json(api_history())
        elif self.path.startswith("/api/report"):
            from urllib.parse import parse_qs, urlparse

            q = parse_qs(urlparse(self.path).query)
            self._json(api_report((q.get("id") or [""])[0]))
        elif route.startswith("/api/"):
            # 接口走 JSON：调用方是脚本，给 HTML 反而没法解析
            self._json({"ok": False, "error": "not found"}, 404)
        else:
            # 页面走人看的 404：附错地址的人多半是投简历的人，不能甩他一行 JSON。
            # 传入原始 self.path（含查询串），页内会做转义。
            self._send(404, info_pages.render_not_found(self.path).encode("utf-8"),
                       "text/html; charset=utf-8")

    def _download(self) -> None:
        """按 review_id 下载它自己的报告，客户端不能传任意文件路径。"""
        from urllib.parse import parse_qs, quote, urlparse

        q = parse_qs(urlparse(self.path).query)
        review_id = (q.get("id") or [""])[0]
        kind = (q.get("kind") or ["md"])[0]
        if kind not in {"md", "docx", "json"}:
            kind = "md"
        ext = {"md": ".md", "docx": ".docx", "json": ".json"}[kind]
        if not review_id:
            self._json({"ok": False, "error": "缺少记录 ID"}, 400)
            return
        if not _valid_review_id(review_id):
            self._json({"ok": False, "error": "记录 ID 不对"}, 400)
            return
        entry = _history_find(review_id)
        if not entry:
            self._json({"ok": False, "error": "找不到这份记录"}, 404)
            return
        paths = _report_paths(entry)
        f = paths[ext] if paths else None
        if not f or not f.exists():
            self._json({"ok": False, "error": "文件还没生成，先评一次"}, 404)
            return
        data = f.read_bytes()
        ctype = {
            "md": "text/markdown; charset=utf-8",
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "json": "application/json; charset=utf-8",
        }[kind]
        download_name = (entry.get("name") or "resume") + ext
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Disposition",
                         f"attachment; filename*=UTF-8''{quote(download_name)}")
        self.end_headers()
        self.wfile.write(data)

    def do_DELETE(self):  # noqa: N802
        from urllib.parse import parse_qs, urlparse

        parsed = urlparse(self.path)
        if parsed.path == "/api/report":
            q = parse_qs(parsed.query)
            res = api_delete_report((q.get("id") or [""])[0])
            code = res.pop("_status", 200) if isinstance(res, dict) else 200
            self._json(res, code)
            return
        self._json({"ok": False, "error": "not found"}, 404)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            # 必须把请求体读掉再回：直接 413 关连接，客户端会拿到 connection reset，
            # 页面上就变成"服务端异常"而不是「文件太大」。
            left = min(length, 80 * 1024 * 1024)
            while left > 0:
                chunk = self.rfile.read(min(256 * 1024, left))
                if not chunk:
                    break
                left -= len(chunk)
            self.close_connection = True
            self._json({"ok": False, "error": "文件太大（上限 30MB），压缩后再试"}, 413)
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception:  # noqa: BLE001
            self._json({"ok": False, "error": "请求体不是合法 JSON"}, 400)
            return

        try:
            if self.path == "/api/extract":
                # 提取只在本机解析，不调模型：单独一个桶，别占用评审额度
                ok_rl, why = allow_request(
                    _client_ip(self), 1, limit=EXTRACT_PER_HOUR, daily=0,
                    bucket="extract",
                )
                if not ok_rl:
                    self._json({"ok": False, "code": "RATE_LIMITED", "error": why}, 429)
                    return
                res = api_extract(payload)
                code = res.pop("_status", 200) if isinstance(res, dict) else 200
                self._json(res, code)
            elif self.path in ("/api/review", "/api/review/start"):
                # 先确认「有正文可评」再扣额度：会话过期不该花掉一次评审额度。
                # 旧顺序是先扣后查，用户重启实例后点一次就少一次，重试还要再少。
                _sess, _sess_err = session_for_review(payload)
                if _sess_err:
                    self._json(_sess_err, 200)
                    return
                try:
                    reps = int(payload.get("repeat") or 1)
                except (TypeError, ValueError):
                    reps = 1
                reps = max(1, min(3, reps))
                # 谁付钱谁受限：自带 key 花的是自己的额度，只留防刷上限；
                # 规则引擎不调模型，按 1 次请求计，也不占全站额度。
                # 没有"用站长 key"这条路径，所以不存在"按调用次数计全站额度"。
                byok = bool(str(payload.get("api_key") or "").strip())
                if byok:
                    ok_rl, why = allow_request(
                        _client_ip(self), 1,
                        limit=max(RATE_PER_HOUR * 10, 120), daily=0,
                        bucket="review-byok",
                    )
                else:
                    ok_rl, why = allow_request(_client_ip(self), 1, daily=0)
                if not ok_rl:
                    self._json({"ok": False, "code": "RATE_LIMITED", "error": why}, 429)
                    return
                if self.path == "/api/review/start":
                    self._json(api_review_start(payload), 202)
                else:
                    t0 = time.time()
                    res = api_review(payload)
                    _note_review(res, int((time.time() - t0) * 1000),
                                 res.get("engine") or "local-rules")
                    self._json(res)
            elif self.path == "/api/key/check":
                # 验证 key 会真打一次上游，所以单独限流（比评审严格得多）
                ok_rl, why = allow_request(
                    _client_ip(self), 1, limit=KEY_CHECK_PER_HOUR, daily=KEY_CHECK_DAILY,
                )
                if not ok_rl:
                    self._json({"ok": False, "code": "RATE_LIMITED", "error": why}, 429)
                    return
                self._json(api_key_check(payload))
            elif self.path == "/api/jd/fetch":
                # 独立桶：抓网页和评审额度互不相干，但本身要卡得更紧
                ok_rl, why = allow_request(
                    _client_ip(self), 1, limit=JD_FETCH_PER_HOUR, daily=0,
                    bucket="jd-fetch",
                )
                if not ok_rl:
                    self._json({"ok": False, "code": "RATE_LIMITED", "error": why}, 429)
                    return
                self._json(api_jd_fetch(payload))
            elif self.path.startswith("/api/chat/"):
                # 改稿工作台的请求全是「访客自己的 key 在花钱」，限流按自带 key 的宽松档，
                # 但同样留一道防刷上限；step 是动作名（start/send/apply/undo/score）。
                step = self.path[len("/api/chat/"):].strip("/")
                ok_rl, why = allow_request(
                    _client_ip(self), 1,
                    limit=max(RATE_PER_HOUR * 10, 120), daily=0,
                    bucket="chat",
                )
                if not ok_rl:
                    self._json({"ok": False, "code": "RATE_LIMITED", "error": why}, 429)
                    return
                handlers = {
                    "start": api_chat_start,
                    "pending": api_chat_pending,
                    "send": api_chat_send,
                    "edit": api_chat_edit,
                    "apply": api_chat_apply,
                    "undo": api_chat_undo,
                    "score": api_chat_score,
                    "jd": api_chat_jd,
                    "tailor": api_chat_tailor,
                    "tailor/apply": api_chat_tailor_apply,
                    "restore": api_chat_restore,
                }
                fn = handlers.get(step)
                if not fn:
                    self._json({"ok": False, "error": "not found"}, 404)
                else:
                    self._json(fn(payload))
            else:
                self._json({"ok": False, "error": "not found"}, 404)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._json({"ok": False, "error": f"服务端异常：{exc}"}, 500)


def main() -> int:
    global MOCK
    ap = argparse.ArgumentParser(description="简历评审助手 · 本地网站")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"),
                    help="默认只监听本机；容器/公开部署用 0.0.0.0")
    ap.add_argument("--mock", action="store_true", help="不调模型，用假数据验界面")
    args = ap.parse_args()
    MOCK = args.mock

    run_eval.load_dotenv(ROOT / ".env")

    if not MOCK and not os.environ.get("DSH_LLM_API_KEY"):
        print("[提示] 本机没有 .env key：这不影响别人使用网站，"
              "访客填自己的 key 就能出完整报告，不填则走规则引擎。",
              file=sys.stderr)

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    srv.daemon_threads = True

    # 浏览器打开 localhost 时可能走 IPv6(::1)，只监听 IPv4 会 fetch 失败。
    # 额外起一个 ::1 的监听，失败就算了（系统没开 IPv6 很常见）。
    def _serve_v6():
        import socket

        class V6(ThreadingHTTPServer):
            address_family = socket.AF_INET6

        try:
            s6 = V6(("::1", args.port), Handler)
            s6.daemon_threads = True
            s6.serve_forever()
        except OSError:
            pass

    threading.Thread(target=_serve_v6, daemon=True).start()

    url = f"http://{args.host}:{args.port}"
    print(f"简历评审助手已启动：{url}")
    print(f"  如果 localhost 打不开，用 127.0.0.1；两个地址都已监听")
    print(f"默认模型：{os.environ.get('DSH_LLM_MODEL', 'deepseek-chat')}"
          f"{'（MOCK 模式，不调模型）' if MOCK else ''}（访客不填模型名时用它）")
    print(f"评价标准：{run_eval.DEFAULT_PROMPT_VERSION}（与 key、模型、接口地址无关，所有人同一套）")
    print("计费方式：访客自带 key —— 网页**不会**用你 .env 里的 key；")
    print("          不填 key 就走本地规则引擎（零成本，不调模型）")
    print(f"限流：自带 key 的仅防刷；规则引擎不占额度  单 IP {RATE_PER_HOUR} 次/小时，"
          f"全站 {DAILY_LIMIT} 次/天（可用 RATE_PER_HOUR / DAILY_LIMIT 调）")
    print(f"报告目录：{REPORTS}")
    if EPHEMERAL:
        print("留存策略：ephemeral —— 报告与历史只活在当前进程，重启即清空（页面已写明，不承诺留档）")
    else:
        print(f"留存策略：local —— 报告与历史保存在 {REPORTS}，重启后仍可查看")
    print("按 Ctrl+C 停止")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
