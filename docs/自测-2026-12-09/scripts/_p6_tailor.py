"""2.9.0 后端冒烟：JD → 定向改写（无 Key 规则模式）→ 采纳/拒绝 → 导出 → 回退。"""
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8961"
ROOT = Path(__file__).resolve().parent
TEXT = (ROOT / "docs" / "自测-2026-12-09" / "sample-resume.txt").read_text(encoding="utf-8")
JD = """AI 产品经理（大模型应用）
职责：负责大模型应用的产品设计；搭建评测集与指标口径；与算法、工程协作推进落地。
要求：熟悉 Prompt 设计与评测方法；有数据分析能力（SQL）；有从 0 到 1 的经验；跨部门沟通。"""


def post(path, payload):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=60) as r:
        return r.status, r.headers, r.read()


def main():
    code, out = post("/api/chat/start", {"text": TEXT, "job": "AI 产品经理", "mode": "local"})
    print("start", code, out.get("chat_id"), out.get("score"), out.get("mode"))
    cid = out.get("chat_id")
    assert code == 200 and cid, out

    code, out = post("/api/chat/jd", {"chat_id": cid, "jd": JD})
    print("jd", code, {k: out.get(k) for k in ("ok", "version", "score", "before", "delta", "coverage")})
    print("   keywords", out.get("keywords"))

    code, out = post("/api/chat/tailor", {"chat_id": cid})
    print("tailor", code, out.get("ok"), out.get("mode"), "changes", len(out.get("changes") or []),
          "checklist", len(out.get("checklist") or []))
    for row in (out.get("checklist") or [])[:3]:
        print("   -", row)

    code, out = post("/api/chat/tailor/apply", {"chat_id": cid, "change_ids": []})
    print("apply-empty", code, out.get("code"), out.get("error"))

    code, out = post("/api/chat/restore", {"chat_id": cid, "version": 1})
    print("restore-v1", code, out.get("ok"), out.get("code"), "version", out.get("version"))

    code, headers, raw = get(f"/api/chat/export?chat_id={cid}&kind=md")
    print("export-md", code, headers.get("Content-Type"), len(raw), raw[:40].decode("utf-8", "replace"))
    code, headers, raw = get(f"/api/chat/export?chat_id={cid}&kind=docx&version=2")
    print("export-docx", code, headers.get("Content-Type"), len(raw), raw[:2])

    code, out = post("/api/jd/fetch", {"url": "http://127.0.0.1:8961/api/health"})
    print("jd-fetch-local", code, out.get("code"), str(out.get("error"))[:60])
    code, out = post("/api/jd/fetch", {"url": "file:///etc/passwd"})
    print("jd-fetch-file", code, out.get("code"), str(out.get("error"))[:60])


if __name__ == "__main__":
    sys.exit(main())
