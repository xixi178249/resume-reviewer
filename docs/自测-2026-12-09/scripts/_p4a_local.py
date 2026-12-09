# -*- coding: utf-8 -*-
"""P4a 本地破坏性测试：输入边界、并发、会话隔离、写盘卫生。只打 127.0.0.1:8931。"""
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
BASE = "http://127.0.0.1:8931"
ROOT = Path("D:/嘻嘻哈哈/vibecoding项目/resume-reviewer")
FULL = Path("D:/嘻嘻哈哈/vibecoding项目/_resume_full.txt").read_text(encoding="utf-8")
rows = []


def call(path, payload=None, method="POST", timeout=60):
    data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, headers={"Content-Type": "application/json"}, method=method)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body, code = r.read(), r.status
    except urllib.error.HTTPError as e:
        body, code = e.read(), e.code
    except Exception as e:  # noqa: BLE001
        return {"_code": 0, "_err": repr(e)}
    try:
        js = json.loads(body.decode("utf-8"))
    except Exception:  # noqa: BLE001
        js = {"_raw": body.decode("utf-8", "replace")[:300]}
    js["_code"] = code
    js["_ms"] = int((time.time() - t0) * 1000)
    return js


def ck(name, cond, got="", want=""):
    rows.append({"check": name, "ok": bool(cond), "got": str(got)[:180], "want": want})
    print(("PASS " if cond else "FAIL ") + name + " | " + str(got)[:180])


def reports_count():
    d = ROOT / "reports"
    return len(list(d.glob("*.json"))) if d.exists() else 0


# 1) 上界与下界
before = reports_count()
for chars, expect in ((39, "TEXT_TOO_SHORT"), (40, None), (120, None), (121, None)):
    text = ("产品运营实习，负责会员活动，做过数据报表。会用 SQL 和 Python 做分析。" * 40)[:chars]
    r = call("/api/extract", {"text": text})
    code = r.get("code") or ("ok" if r.get("ok") else r.get("error"))
    ck(f"{chars} 字提取", (expect in str(code)) if expect else bool(r.get("ok")), (code, str(r.get("error"))[:60]))

too_long = "产品运营实习，负责会员活动，做过数据报表，会用 SQL 与 Python。" * 200
r = call("/api/extract", {"text": too_long[:5200]})
r2 = call("/api/review", {"session_id": r.get("session_id"), "job": "运营", "mode": "local"})
ck("超长正文在评审前被拦", r2.get("code") == "RESUME_TOO_LONG", (r2.get("code"), str(r2.get("error"))[:80]))
ck("超长被拦时不写 reports/", reports_count() == before, (before, reports_count()))

# 2) 乱码 / 占位 / 注入样式文本
for name, text in (("乱码", "asdfghjkl " * 30), ("占位", "test"), ("JSON 片段", '{"a":1,"b":2}'), ("HTML", "<script>alert(1)</script>" * 6)):
    r = call("/api/extract", {"text": text})
    ck(f"{name} 被拒", (r.get("ok") is False) or r.get("code") in ("TEXT_TOO_SHORT", "RESUME_TOO_THIN"), (r.get("code"), r.get("chars"), str(r.get("error"))[:60]))

# 3) 路径穿越 / 下载接口
for q in ("/api/download?id=../../etc/passwd&kind=md", "/api/download?id=..%2F..%2Fetc%2Fpasswd&kind=json",
          "/api/report?id=../../config/rubric", "/../../config/rubric.yaml", "/%2e%2e/%2e%2e/config/rubric.yaml"):
    try:
        with urllib.request.urlopen(BASE + q, timeout=20) as rr:
            body, code = rr.read()[:200], rr.status
    except urllib.error.HTTPError as e:
        body, code = e.read()[:200], e.code
    except Exception as e:  # noqa: BLE001
        body, code = repr(e).encode(), 0
    ck(f"穿越被挡 {q[:34]}", b"weights" not in body and b"root:" not in body, (code, body[:60]))

# 4) 并发：同一 IP 10 并发开工作台，检查会话不串
results = []
lock = threading.Lock()


def worker(i):
    text = FULL.replace("李雷", f"李雷{i:02d}").replace("13800000000", f"1380000{i:04d}")
    r = call("/api/chat/start", {"text": text, "job": f"岗位{i}"})
    with lock:
        results.append((i, r.get("chat_id"), r.get("_code"), (r.get("error") or "")[:60]))


ts = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
[t.start() for t in ts]
[t.join() for t in ts]
ids = [r[1] for r in results if r[1]]
ck("10 并发全部成功", all(r[2] == 200 for r in results) and len(ids) == 10, (len(ids), [r[2] for r in results]))
ck("10 个 chat_id 互不相同", len(set(ids)) == len(ids) == 10, len(set(ids)))
# 各自读回正文，确认没串
mismatch = []
for i, cid, _c, _e in results:
    if not cid:
        continue
    g = call(f"/api/chat/text?chat_id={cid}", method="GET")
    if f"李雷{i:02d}" not in (g.get("text") or ""):
        mismatch.append(i)
ck("并发会话正文不串", not mismatch, mismatch)

# 5) 版本链并发写：同一 chat 两个线程同时 edit，检查不会产生两条同父版本
cid = ids[0]
outs = []


def edit_worker(tag):
    r = call("/api/chat/edit", {"chat_id": cid, "text": FULL.replace("李雷", "李雷" + tag)})
    with lock:
        outs.append((tag, r.get("ok"), r.get("version"), (r.get("error") or "")[:50]))


e1 = threading.Thread(target=edit_worker, args=("A",))
e2 = threading.Thread(target=edit_worker, args=("B",))
e1.start(); e2.start(); e1.join(); e2.join()
vs = call(f"/api/chat/versions?chat_id={cid}", method="GET").get("versions") or []
parents = [v.get("parent") for v in vs]
ck("并发编辑后版本链仍线性", len(parents) == len(set(parents)), (outs, parents))

bad = [r for r in rows if not r["ok"]]
print(f"\n合计 {len(rows)} 项，失败 {len(bad)} 项")
Path("D:/嘻嘻哈哈/vibecoding项目/resume-reviewer/docs/自测-2026-12-09/p4a-local-abuse.json").write_text(
    json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
