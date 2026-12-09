"""线上工作台 AI 模式实测（真 Key）：start → send → apply → versions。"""
import json
import sys
import time
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE = "https://resume-reviewer-x3pf.onrender.com"
KEY = "sk-517ce5b3dc5f4b8188cdbe9b9986310e"
OUT = r"D:/嘻嘻哈哈/vibecoding项目/resume-reviewer/docs/自测-2026-12-09/p3b-live-chat.json"
TEXT = open(r"D:/嘻嘻哈哈/vibecoding项目/_resume_full.txt", encoding="utf-8").read()


def post(path, data, timeout=300):
    req = urllib.request.Request(BASE + path, data=json.dumps(data).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as f:
            return f.status, json.loads(f.read() or b"{}"), round(time.time() - t0, 1)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw or b"{}"), round(time.time() - t0, 1)
        except Exception:
            return e.code, {"raw": raw[:300].decode("utf-8", "replace")}, round(time.time() - t0, 1)


def get(path, timeout=120):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as f:
        return json.loads(f.read() or b"{}")


st, ch, dt = post("/api/chat/start", {"text": TEXT, "job": "AI 产品实习", "industry": "ai_product",
                                      "api_key": KEY, "model": "deepseek-flash"})
print("start", st, dt, "ok", ch.get("ok"), "mode", ch.get("mode"), "chat_id", ch.get("chat_id"),
      "version", ch.get("version"), "score", ch.get("score"), ch.get("code"), str(ch.get("error"))[:80])
res = {"start": ch}
cid = ch.get("chat_id")
if cid:
    st, snd, dt = post("/api/chat/send", {"chat_id": cid,
                                          "message": "把第 2 条（订单模块接口那条）改写成能直接放进简历的句子，保留 12→4、800ms→210ms 这些数字。"}, timeout=420)
    pats = snd.get("patches") or []
    print("send", st, dt, "ok", snd.get("ok"), "patches", len(pats), "mode", snd.get("mode"))
    print("  stages", json.dumps(snd.get("stages"), ensure_ascii=False)[:300])
    print("  reply", (snd.get("reply") or "")[:300].replace("\n", " "))
    for p in pats[:3]:
        print("  patch", p.get("id"), "| kind", p.get("kind") or p.get("category"),
              "| quote", (p.get("quote") or "")[:40], "| new", (p.get("new_text") or "")[:80])
    res["send"] = snd
    if pats:
        ids = [pats[0].get("id")]
        st, ap, dt = post("/api/chat/apply", {"chat_id": cid, "patch_ids": ids, "fills": {}}, timeout=420)
        print("apply", st, dt, "ok", ap.get("ok"), "version", ap.get("version"), "score", ap.get("score"),
              "before", ap.get("before"), "delta", ap.get("delta"), ap.get("code"), str(ap.get("error"))[:120])
        res["apply"] = ap
    versions = get(f"/api/chat/versions?chat_id={cid}")
    print("versions", [(v.get("version"), v.get("score"), v.get("source")) for v in versions.get("versions", [])])
    res["versions"] = versions

json.dump(res, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("saved", OUT)
