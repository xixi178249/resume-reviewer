# -*- coding: utf-8 -*-
"""P3b 改稿工作台（无 Key / rules 模式）线上全链：start → send → 自己改 → apply 拒绝 → undo。"""
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
BASE = "https://resume-reviewer-x3pf.onrender.com"
OUT = Path("D:/嘻嘻哈哈/vibecoding项目/resume-reviewer/docs/自测-2026-12-09")
TEXT = Path("D:/嘻嘻哈哈/vibecoding项目/_resume_full.txt").read_text(encoding="utf-8")
rows = []
raw = {}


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
        return {"_code": 0, "_err": repr(e), "_ms": 0}
    try:
        js = json.loads(body.decode("utf-8"))
    except Exception:  # noqa: BLE001
        js = {"_raw": body.decode("utf-8", "replace")[:400]}
    js["_code"], js["_ms"] = code, int((time.time() - t0) * 1000)
    return js


def ck(name, cond, got="", want=""):
    rows.append({"check": name, "ok": bool(cond), "got": str(got)[:200], "want": want})
    print(("PASS " if cond else "FAIL ") + name + " | " + str(got)[:200])


s = post("/api/chat/start", {"text": TEXT, "job": "产品运营", "mode": "local"})
raw["start"] = s
ck("开工作台 200", s.get("_code") == 200 and s.get("ok"), (s.get("_code"), s.get("ok"), s.get("error")))
cid = s.get("chat_id")
ck("返回 chat_id/doc_id/version", bool(cid and s.get("doc_id") and s.get("version")), (cid, s.get("doc_id"), s.get("version")))
ck("start 带 retention 与 mode=rules", bool(s.get("retention")) and s.get("mode") == "rules", (s.get("mode"), str(s.get("retention"))[:60]))

p = post("/api/chat/pending", {"chat_id": cid}) if False else None
# pending 是 GET
def get(path):
    try:
        with urllib.request.urlopen(BASE + path, timeout=90) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return {"_code": e.code, **(json.loads(e.read().decode("utf-8")) or {})}
        except Exception:  # noqa: BLE001
            return {"_code": e.code}
    except Exception as e:  # noqa: BLE001
        return {"_err": repr(e)}

g = get(f"/api/chat/pending?chat_id={cid}")
raw["pending0"] = g
ck("pending 初始为空", g.get("_code") is None and (g.get("patches") in (None, [], {})) or g.get("ok") is True, str(g)[:160])

# 提要求（rules 模式）
t0 = time.time()
m = post("/api/chat/send", {"chat_id": cid, "message": "帮我把第一条经历写得更具体，说明基线和怎么算的"})
raw["send"] = m
ck("send 200", m.get("_code") == 200 and m.get("ok"), (m.get("_code"), m.get("ok"), m.get("error")))
reply = m.get("reply") or m.get("message") or ""
ck("rules 模式给出人话回复", bool(reply) and len(reply) > 20, reply[:160])
ck("rules 模式不伪造补丁", not m.get("patches"), f"patches={m.get('patches')}")
ck("回复说明要自己改", ("自己改" in reply) or ("写进" in reply) or ("版本" in reply), reply[:160])

# 自己改这一版：真改一句
new_text = TEXT.replace("次月留存从 31% 提升到 44%", "次月留存从 31% 提升到 44%（分母＝当月新增注册用户）")
e = post("/api/chat/edit", {"chat_id": cid, "text": new_text})
raw["edit"] = e
ck("edit 存新版本", e.get("_code") == 200 and e.get("ok"), (e.get("_code"), e.get("ok"), e.get("error")))
ck("edit 给出新版本号与分数", bool(e.get("version")) and e.get("score") is not None, (e.get("version"), e.get("score"), e.get("before"), e.get("delta")))

# 一字不改再存一次：应被拒（v2.6.1 的 CRLF 归一只对换行，这里真没改）
e2 = post("/api/chat/edit", {"chat_id": cid, "text": new_text})
raw["edit_same"] = e2
ck("同一正文再保存被拒", e2.get("ok") is False and (e2.get("code") in ("CHAT_UNCHANGED", "UNCHANGED") or "一样" in str(e2.get("error"))), (e2.get("code"), str(e2.get("error"))[:80]))

v = get(f"/api/chat/versions?chat_id={cid}")
raw["versions"] = v
ck("版本链 2 条", isinstance(v.get("versions"), list) and len(v["versions"]) >= 2, str(v)[:200])

u = post("/api/chat/undo", {"chat_id": cid, "to": 1})
raw["undo"] = u
ck("撤回可用", u.get("_code") == 200 and u.get("ok"), (u.get("_code"), u.get("ok"), str(u.get("error"))[:80]))

bad = [r for r in rows if not r["ok"]]
(OUT / "p3b-chat-rules.json").write_text(json.dumps({"rows": rows, "raw": raw}, ensure_ascii=False, indent=2)[:60000], encoding="utf-8")
print(f"\n合计 {len(rows)} 项，失败 {len(bad)} 项")
