# -*- coding: utf-8 -*-
"""P3 真实模型链路：AI 深评（BYOK）。Key 只从环境变量 KEY 读，不落盘。"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
BASE = "https://resume-reviewer-x3pf.onrender.com"
KEY = os.environ.get("KEY", "").strip()
OUT = Path("D:/嘻嘻哈哈/vibecoding项目/resume-reviewer/docs/自测-2026-12-09")
OUT.mkdir(parents=True, exist_ok=True)
SID = sys.argv[1] if len(sys.argv) > 1 else ""


def post(path, payload, timeout=180):
    req = urllib.request.Request(BASE + path, data=json.dumps(payload, ensure_ascii=False).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body, code = r.read(), r.status
    except urllib.error.HTTPError as e:
        body, code = e.read(), e.code
    except Exception as e:  # noqa: BLE001
        return {"code": 0, "error": repr(e), "ms": 0}
    dt = int((time.time() - t0) * 1000)
    try:
        js = json.loads(body.decode("utf-8"))
    except Exception:  # noqa: BLE001
        js = {"_raw": body.decode("utf-8", "replace")[:500]}
    js["_code"], js["_ms"] = code, dt
    return js


assert KEY.startswith("sk-"), "环境变量 KEY 没传进来"

# 0) Key 校验（真打一次上游；限流 10/h，可能 429）
kc = post("/api/key/check", {"key": KEY, "base_url": "https://api.deepseek.com", "model": "deepseek-chat"})
print("KEYCHECK", json.dumps({k: kc.get(k) for k in ("ok", "code", "error", "_code", "_ms", "model", "base_url") if k in kc}, ensure_ascii=False))

# 1) 需要 session：优先复用
sid = SID
if not sid:
    ext = post("/api/extract", {"text": (Path("D:/嘻嘻哈哈/vibecoding项目/_resume_full.txt").read_text(encoding="utf-8"))})
    sid = ext.get("session_id")
    print("EXTRACT", ext.get("_code"), ext.get("chars"), sid, ext.get("error"))
assert sid, "没有 session"

# 2) AI 深评
t0 = time.time()
r = post("/api/review", {"session_id": sid, "job": "产品运营", "industry": "ai_product",
                         "api_key": KEY, "mode": "llm", "repeat": 1})
ms = r.get("_ms")
rep = r.get("report") or ""
print("REVIEW", json.dumps({
    "code": r.get("_code"), "ok": r.get("ok"), "ms": ms, "engine": r.get("engine"), "model": r.get("model"),
    "score": r.get("score"), "verdict": r.get("verdict"), "gates": r.get("gates"),
    "format": r.get("format"), "format_label": r.get("format_label"), "format_known": r.get("format_known"),
    "report_len": len(rep), "error": r.get("error"), "warnings": (r.get("warnings") or [])[:4],
    "review_id": r.get("review_id"),
}, ensure_ascii=False)[:1200])
secs = ["## 结论", "## 五维单项分", "## 招聘系统（ATS）", "## 面试官会怎么追问", "## 今天先做这一件事", "计分口径", "保存方式", "复算"]
print("SECTIONS", json.dumps({s: (s in rep) for s in secs}, ensure_ascii=False))
if rep:
    for line in rep.splitlines():
        if "复算" in line or "计分口径" in line:
            print("LINE", line[:260])

saved = {k: v for k, v in r.items() if k not in ("report", "paste")}
saved["report_head"] = rep[:4000]
(OUT / "p3-llm-review.json").write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8")
print("SAVED", OUT / "p3-llm-review.json")
