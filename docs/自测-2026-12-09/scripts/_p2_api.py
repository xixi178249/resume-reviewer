# -*- coding: utf-8 -*-
"""P2 线上接口矩阵：正常与异常路径，全部真请求。证据落 docs/自测-2026-12-09/api-probe.json"""
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
BASE = "https://resume-reviewer-x3pf.onrender.com"
OUT = Path("D:/嘻嘻哈哈/vibecoding项目/resume-reviewer/docs/自测-2026-12-09")
OUT.mkdir(parents=True, exist_ok=True)
rows = []


def call(method, path, payload=None, timeout=120, raw=None, ctype=None):
    url = BASE + path
    data = None
    headers = {"Accept": "application/json"}
    if raw is not None:
        data = raw.encode("utf-8")
        headers["Content-Type"] = ctype or "application/json"
    elif payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            code = r.status
            cto = r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        body = e.read()
        code = e.code
        cto = e.headers.get("Content-Type", "") if e.headers else ""
    except Exception as e:  # noqa: BLE001
        body, code, cto = repr(e).encode(), 0, ""
    dt = round(time.time() - t0, 2)
    try:
        js = json.loads(body.decode("utf-8"))
    except Exception:  # noqa: BLE001
        js = None
    return {"path": path, "method": method, "code": code, "ms": int(dt * 1000), "ctype": cto,
            "json": js, "text": None if js else body.decode("utf-8", "replace")[:400]}


def ck(name, cond, got, want=""):
    rows.append({"check": name, "ok": bool(cond), "got": got, "want": want})
    print(("PASS " if cond else "FAIL ") + name + " | got=" + str(got)[:180] + (" | want=" + str(want)[:120] if want else ""))


FULL = (
    "姓名：李雷　电话：13800000000　邮箱：lilei@example.com\n"
    "教育背景：某大学 信息管理 本科 2019.09—2023.06 GPA 3.6/4.0\n"
    "工作经历：某某科技 产品运营 2023.07—至今\n"
    "- 负责会员体系运营，搭建分层召回机制，次月留存从 31% 提升到 44%\n"
    "- 参与订单模块重构，接口从 12 个减到 4 个，平均响应从 800ms 降到 210ms\n"
    "- 用 Python 写对账脚本，人工对账从每周 6 小时降到 40 分钟\n"
    "项目：会员权益配置平台，把权益规则从硬编码迁到配置中心，活动上线从 3 天缩短到 4 小时\n"
    "技能：SQL、Python、Axure、数据分析\n"
    "获奖：校级优秀毕业生\n"
)
DRAFT = "做过用户运营，负责会员和活动，写过一些数据报表，会 SQL 和 Python，想找产品运营的实习。"
GARBAGE = "asdfghjkl qwertyuiop zxcvbnm " * 8

res = {}
res["health"] = call("GET", "/api/health")
ck("健康检查 200", res["health"]["code"] == 200, res["health"]["code"])
ck("健康检查给 limits/thin", bool(res["health"]["json"] and res["health"]["json"].get("limits")), res["health"]["json"].get("limits") if res["health"]["json"] else None)

res["extract_empty"] = call("POST", "/api/extract", {})
ck("空 body 被拒且有 code", res["extract_empty"]["code"] in (400, 422) or (res["extract_empty"]["json"] or {}).get("ok") is False, (res["extract_empty"]["code"], res["extract_empty"]["json"]))

res["extract_junk"] = call("POST", "/api/extract", {"text": "test"})
ck("占位符被拒", (res["extract_junk"]["json"] or {}).get("code") == "RESUME_TOO_THIN", (res["extract_junk"]["json"] or {}).get("code"), "RESUME_TOO_THIN")

res["extract_garbage"] = call("POST", "/api/extract", {"text": GARBAGE})
ck("乱码被拒", (res["extract_garbage"]["json"] or {}).get("code") == "RESUME_TOO_THIN", (res["extract_garbage"]["json"] or {}).get("code"), "RESUME_TOO_THIN")
ck("乱码文案不再自相矛盾", "低于 40 字" not in ((res["extract_garbage"]["json"] or {}).get("error") or ""), (res["extract_garbage"]["json"] or {}).get("error"))

res["extract_full"] = call("POST", "/api/extract", {"text": FULL})
sid = (res["extract_full"]["json"] or {}).get("session_id")
ck("完整简历提取成功", bool(sid), sid)
ck("提取返回 chars", (res["extract_full"]["json"] or {}).get("chars", 0) > 200, (res["extract_full"]["json"] or {}).get("chars"))

res["review_unknown_industry"] = call("POST", "/api/review", {"session_id": sid, "job": "产品运营", "industry": "不存在的行业", "mode": "local"})
rj = res["review_unknown_industry"]["json"] or {}
ck("未知行业不报错但给提示", res["review_unknown_industry"]["code"] == 200 and any("不在配置" in (w if isinstance(w, str) else json.dumps(w, ensure_ascii=False)) for w in (rj.get("warnings") or [])), [str(w)[:60] for w in (rj.get("warnings") or [])])

res["review_bad_session"] = call("POST", "/api/review", {"session_id": "nope-123", "job": "x", "mode": "local"})
ck("坏 session 有明确 code", (res["review_bad_session"]["json"] or {}).get("code") in ("NO_SESSION", "SESSION_NOT_FOUND", "TEXT_TOO_SHORT"), (res["review_bad_session"]["json"] or {}).get("code"))

res["review_ok"] = call("POST", "/api/review", {"session_id": sid, "job": "产品运营", "industry": "ai_product", "mode": "local"})
ok = res["review_ok"]["json"] or {}
rid = ok.get("review_id")
ck("规则引擎出分", isinstance(ok.get("score"), int), (ok.get("score"), ok.get("verdict")))
ck("报告含五维表/ATS/追问", all(k in (ok.get("report") or "") for k in ("## 五维单项分", "## 招聘系统（ATS）", "## 面试官会怎么追问")), [k for k in ("## 五维单项分", "## 招聘系统（ATS）", "## 面试官会怎么追问") if k not in (ok.get("report") or "")])
ck("报告含计分口径与保存方式", "计分口径" in (ok.get("report") or "") and "保存方式" in (ok.get("report") or ""), "口径/留存")

res["report"] = call("GET", f"/api/report?id={rid}")
ck("按 id 取回报告 JSON", res["report"]["code"] == 200 and (res["report"]["json"] or {}).get("overall_score") is not None, (res["report"]["code"], (res["report"]["json"] or {}).get("overall_score")))

for kind, want in (("md", 200), ("json", 200), ("docx", 200), ("exe", 400)):
    r = call("GET", f"/api/download?id={rid}&kind={kind}")
    res[f"download_{kind}"] = r
    ck(f"下载 kind={kind}", r["code"] == want, (r["code"], r["ctype"], len(r["text"] or "")))

res["history"] = call("GET", "/api/history")
ck("历史 200 且是列表", res["history"]["code"] == 200 and isinstance((res["history"]["json"] or {}).get("items", []), list), res["history"]["code"])

res["metrics"] = call("GET", "/api/metrics")
ck("metrics 200", res["metrics"]["code"] == 200, res["metrics"]["code"])

res["api404"] = call("GET", "/api/nope")
ck("/api/nope 是 JSON 404", res["api404"]["code"] == 404 and "json" in res["api404"]["ctype"], (res["api404"]["code"], res["api404"]["ctype"]))

res["bad_json"] = call("POST", "/api/extract", raw="{not json", ctype="application/json")
ck("坏 JSON 有 400 且有提示", res["bad_json"]["code"] in (400, 422), (res["bad_json"]["code"], (res["bad_json"]["json"] or {}).get("code")))

res["keycheck_bad"] = call("POST", "/api/key/check", {"key": "sk-bogus-000000000000"})
kc = res["keycheck_bad"]["json"] or {}
ck("假 Key 被识别且文案可读", res["keycheck_bad"]["code"] in (200, 400) and (kc.get("ok") is False), (res["keycheck_bad"]["code"], str(kc)[:160]))

res["chat_nokey"] = call("POST", "/api/chat/start", {"text": FULL, "job": "产品运营", "mode": "local"})
cn = res["chat_nokey"]["json"] or {}
ck("无 Key 也能开工作台（v2.6 起）", res["chat_nokey"]["code"] == 200 and bool(cn.get("chat_id") or cn.get("ok")), (res["chat_nokey"]["code"], str(cn)[:140]))

cid = cn.get("chat_id")
if cid:
    res["chat_pending"] = call("GET", f"/api/chat/pending?chat_id={cid}")
    ck("pending 可用", res["chat_pending"]["code"] == 200, res["chat_pending"]["code"])
    res["chat_versions"] = call("GET", f"/api/chat/versions?chat_id={cid}")
    ck("versions 可用", res["chat_versions"]["code"] == 200, res["chat_versions"]["code"])
    res["chat_text"] = call("GET", f"/api/chat/text?chat_id={cid}")
    ck("text 可用", res["chat_text"]["code"] == 200, res["chat_text"]["code"])

res["chat_bad_id"] = call("GET", "/api/chat/pending?chat_id=deadbeefdeadbeef")
ck("坏 chat_id 有明确 code", res["chat_bad_id"]["code"] in (400, 404), (res["chat_bad_id"]["code"], (res["chat_bad_id"]["json"] or {}).get("code")))

bad = [r for r in rows if not r["ok"]]
summary = {"base": BASE, "total": len(rows), "failed": len(bad), "rows": rows, "raw": res}
(OUT / "api-probe.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"\n合计 {len(rows)} 项，失败 {len(bad)} 项 → {OUT / 'api-probe.json'}")
