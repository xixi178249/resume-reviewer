"""线上 AI 深评实测（真 Key，DeepSeek）。跑完把 JSON 落到 docs/自测-2026-12-09/。"""
import json
import sys
import time
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE = "https://resume-reviewer-x3pf.onrender.com"
KEY = "sk-517ce5b3dc5f4b8188cdbe9b9986310e"
OUT = r"D:/嘻嘻哈哈/vibecoding项目/resume-reviewer/docs/自测-2026-12-09/p3-live.json"
TEXT = open(r"D:/嘻嘻哈哈/vibecoding项目/_resume_full.txt", encoding="utf-8").read()


def post(path, data, timeout=300):
    body = json.dumps(data).encode()
    req = urllib.request.Request(BASE + path, data=body, headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as f:
            raw = f.read()
            return f.status, json.loads(raw or b"{}"), round(time.time() - t0, 1)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw or b"{}"), round(time.time() - t0, 1)
        except Exception:
            return e.code, {"raw": raw[:400].decode("utf-8", "replace")}, round(time.time() - t0, 1)


def get(path, timeout=120):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as f:
        return f.status, f.read()


health = json.loads(get("/api/health")[1])
print("health", health.get("version"), "default_model", health.get("default_model"), "default_base", health.get("default_base_url"))

st, kc, dt = post("/api/key/check", {"api_key": KEY, "base_url": health.get("default_base_url") or "", "model": health.get("default_model") or ""}, timeout=120)
print("keycheck", st, dt, json.dumps(kc, ensure_ascii=False)[:200])

st, ex, dt = post("/api/extract", {"text": TEXT})
print("extract", st, dt, "ok", ex.get("ok"), "chars", ex.get("chars"), ex.get("code"), str(ex.get("error"))[:80])
sid = ex.get("session_id")
res = {"health": health, "keycheck": kc, "extract": ex}
if sid:
    st, rv, dt = post("/api/review", {"session_id": sid, "job": "AI 产品实习", "industry": "ai_product",
                                      "mode": "llm", "api_key": KEY,
                                      "model": health.get("default_model") or "deepseek-flash"}, timeout=420)
    print("review", st, dt, "ok", rv.get("ok"), "score", rv.get("score"), rv.get("verdict"), "engine", rv.get("engine"), rv.get("code"), str(rv.get("error"))[:100])
    res["review"] = rv
    rep = rv.get("report") or ""
    for line in rep.splitlines():
        if line.startswith("> 复算") or line.startswith("## 结论"):
            print("  ", line[:200])
    rid = rv.get("review_id")
    if rid:
        st, raw = get(f"/api/download?id={rid}&kind=json")
        dj = json.loads(raw)
        doc = dj.get("doc") or dj
        print("json", st, "score", doc.get("overall_score"), "industry", doc.get("industry"),
              "dims", {k: (v.get("score") if isinstance(v, dict) else v) for k, v in (doc.get("dimension_scores") or {}).items()})
        res["json"] = {"score": doc.get("overall_score"), "industry": doc.get("industry"),
                       "dims": doc.get("dimension_scores"), "weights_used": doc.get("weights_used")}

json.dump(res, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("saved", OUT)
