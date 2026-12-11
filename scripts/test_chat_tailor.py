"""按 JD 定向改写的整条链：换 JD 重评 → 出改动 → 勾选采纳 → 回退 → 导出。

这个套件盯的是「用户真的能拿到一份针对这岗的简历」：
- 换 JD 只重评当前版，不偷偷造新版本；
- 采纳只写勾了的那几条，编号对不上就一条都不写；
- 占位符没填就先别落盘，落盘后也要能一键回到旧版；
- 导出的 md/docx 是简历正文，不是评审报告。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "web"))

import local_engine  # noqa: E402
import server  # noqa: E402

GOOD_KEY = "sk-" + "b" * 32

RESUME = """求职意向：产品经理
教育经历
某大学 信息管理与信息系统 本科 2022.09-2026.06
项目经历
会员权益配置平台：把权益规则从硬编码迁到配置中心，活动上线从 3 天缩短到 4 小时
技能
SQL Python Axure 数据分析
"""

JD = """AI 产品经理（大模型应用）
职责：负责大模型应用的产品设计；搭建评测集与评测口径；与算法、工程协作推进落地。
要求：熟悉 Prompt 设计与评测方法；有数据分析能力（SQL）；有从 0 到 1 的产品经验；跨部门沟通。
"""

QUOTE = "技能\nSQL Python Axure 数据分析"
NEW_TEXT = "技能\nSQL Python Axure 数据分析 Prompt"

TAILOR_JSON = json.dumps({
    "summary": "把技能栏补上 JD 要的 Prompt，其余不动",
    "changes": [
        {"quote": QUOTE, "new_text": NEW_TEXT,
         "why": "JD 明确要求 Prompt 设计", "keywords": ["Prompt"]},
        {"quote": "会员权益配置平台：把权益规则从硬编码迁到配置中心，活动上线从 3 天缩短到 4 小时",
         "new_text": "主导会员权益配置平台：把权益规则从硬编码迁到配置中心，活动上线从 3 天缩短到 4 小时",
         "why": "把动作写强一点", "keywords": []},
    ],
}, ensure_ascii=False)


def _bomb(*_a, **_kw):
    raise AssertionError("这条路径不该调用模型")


class _Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_reports = server.REPORTS
        self._old_history = server.HISTORY
        self._old_env = os.environ.get("CHAT_STORE_DIR")
        server.REPORTS = Path(self.tmp.name)
        server.HISTORY = server.REPORTS / ".history.json"
        os.environ.pop("CHAT_STORE_DIR", None)
        server.CHATS.clear()
        self.sid = "sess-" + uuid.uuid4().hex
        server.SESSIONS[self.sid] = {
            "name": "测试简历.txt", "text": RESUME, "images": [],
            "images_allowed": False, "notes": [], "content_sha256": "",
        }

    def tearDown(self):
        server.REPORTS = self._old_reports
        server.HISTORY = self._old_history
        if self._old_env is None:
            os.environ.pop("CHAT_STORE_DIR", None)
        else:
            os.environ["CHAT_STORE_DIR"] = self._old_env
        server.CHATS.clear()
        server.SESSIONS.pop(self.sid, None)
        self.tmp.cleanup()

    def start(self, **payload):
        payload.setdefault("session_id", self.sid)
        payload.setdefault("job", "AI 产品经理")
        payload.setdefault("jd", JD)
        return server.api_chat_start(payload)

    def start_model(self):
        with mock.patch.object(server, "_score_in_background", lambda *a, **k: None):
            return self.start(api_key=GOOD_KEY)


class JdSwapTest(_Case):
    def test_start_returns_coverage(self):
        r = self.start()
        self.assertTrue(r["ok"], r.get("error"))
        self.assertIn("大模型", r["keywords"]["gaps"])
        self.assertGreater(r["keywords"]["total"], 0)

    def test_set_jd_rescores_without_new_version(self):
        r = self.start()
        cid = r["chat_id"]
        out = server.api_chat_jd({"chat_id": cid, "jd": JD + "\n加分项：会写 SQL 看板。"})
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["version"], r["version"], "换 JD 不该新建版本，简历正文没变")
        self.assertIsInstance(out["score"], int)
        after = server.api_chat_versions({"chat_id": cid})["versions"]
        self.assertEqual(len(after), 1, "版本数不该变")

    def test_set_jd_rejects_empty(self):
        r = self.start()
        out = server.api_chat_jd({"chat_id": r["chat_id"], "jd": ""})
        # 清空 JD 是允许的（退回通用评审），但必须如实报「没 JD 可对」
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["jd_chars"], 0)


class TailorRulesModeTest(_Case):
    def test_rules_mode_gives_checklist_not_fake_rewrites(self):
        r = self.start()
        with mock.patch.object(server.run_eval, "chat", _bomb):
            out = server.api_chat_tailor({"chat_id": r["chat_id"]})
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["mode"], "rules")
        self.assertEqual(out["changes"], [])
        self.assertTrue(out["checklist"], "没 Key 也要给出「缺什么」的清单")

    def test_apply_without_any_change_is_rejected(self):
        r = self.start()
        out = server.api_chat_tailor_apply({"chat_id": r["chat_id"], "change_ids": []})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "TAILOR_EMPTY")

    def test_short_jd_is_rejected(self):
        r = self.start()
        out = server.api_chat_tailor({"chat_id": r["chat_id"], "jd": "招产品经理"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "TAILOR_JD_TOO_SHORT")


class TailorModelModeTest(_Case):
    def tailor(self):
        start = self.start_model()
        with mock.patch.object(server.run_eval, "chat", return_value=TAILOR_JSON):
            out = server.api_chat_tailor({"chat_id": start["chat_id"]})
        return start, out

    def test_changes_are_numbered_and_confirm_flag_is_set(self):
        start, out = self.tailor()
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["mode"], "model")
        rows = out["changes"]
        self.assertEqual([r["id"] for r in rows], ["t1", "t2"])
        self.assertFalse(rows[0]["needs_user_confirm"])
        self.assertTrue(rows[1]["needs_user_confirm"], "负责→主导必须让用户确认")
        self.assertEqual(rows[0]["keywords"], ["Prompt"])

    def test_apply_writes_new_version_with_score(self):
        start, out = self.tailor()
        def fake_run(prompt, images, n=1, dump=None, resume="", config=None, industry=""):
            doc, gate = local_engine.review_text(resume, "AI 产品经理", industry=industry)
            return doc, [doc["overall_score"]], gate

        with mock.patch.object(server.review_mod, "run_reviews", side_effect=fake_run):
            applied = server.api_chat_tailor_apply(
                {"chat_id": start["chat_id"], "change_ids": ["t1"], "fills": {}},
            )
        self.assertTrue(applied["ok"], applied)
        self.assertGreater(applied["version"], start["version"])
        self.assertIsInstance(applied["score"], int)
        row = next(v for v in applied["versions"] if v["version"] == applied["version"])
        self.assertEqual(row["source"], "tailor")

    def test_unknown_ids_write_nothing(self):
        start, _ = self.tailor()
        out = server.api_chat_tailor_apply(
            {"chat_id": start["chat_id"], "change_ids": ["t99"], "fills": {}},
        )
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "TAILOR_NO_SELECTION")
        versions = server.api_chat_versions({"chat_id": start["chat_id"]})["versions"]
        self.assertEqual(len(versions), 1, "编号对不上时一条都不该写")

    def test_placeholder_blocks_until_filled(self):
        payload = json.dumps({
            "summary": "",
            "changes": [{"quote": "活动上线从 3 天缩短到 4 小时",
                         "new_text": "活动上线从 3 天缩短到 4 小时，覆盖 [待补充：日活] 用户",
                         "why": "", "keywords": []}],
        }, ensure_ascii=False)
        start = self.start_model()
        with mock.patch.object(server.run_eval, "chat", return_value=payload):
            server.api_chat_tailor({"chat_id": start["chat_id"]})
        blocked = server.api_chat_tailor_apply(
            {"chat_id": start["chat_id"], "change_ids": ["t1"], "fills": {}},
        )
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["code"], "TAILOR_NEEDS_FILL")
        self.assertTrue(blocked["pending"])

        def fake_run(prompt, images, n=1, dump=None, resume="", config=None, industry=""):
            doc, gate = local_engine.review_text(resume, "AI 产品经理", industry=industry)
            return doc, [doc["overall_score"]], gate

        with mock.patch.object(server.review_mod, "run_reviews", side_effect=fake_run):
            ok = server.api_chat_tailor_apply({
                "chat_id": start["chat_id"], "change_ids": ["t1"],
                "fills": {"[待补充：日活]": "3000"},
            })
        self.assertTrue(ok["ok"], ok)


class RestoreAndExportTest(_Case):
    def test_restore_creates_new_version_and_keeps_history(self):
        start = self.start()
        cid = start["chat_id"]
        # 手改一版，制造两个版本
        edited = server.api_chat_edit({"chat_id": cid, "text": RESUME + "\n补充：做过 A/B 测试。"})
        self.assertTrue(edited["ok"], edited)
        out = server.api_chat_restore({"chat_id": cid, "version": 1})
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["version"], 3)
        versions = server.api_chat_versions({"chat_id": cid})["versions"]
        self.assertEqual([v["version"] for v in versions], [1, 2, 3])

    def test_restore_same_version_is_noop(self):
        start = self.start()
        out = server.api_chat_restore({"chat_id": start["chat_id"], "version": 1})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "NOTHING_CHANGED")

    def test_export_md_contains_resume_text(self):
        start = self.start()
        data, name, ctype = server.chat_export(start["chat_id"], "", "md")
        self.assertIn("text/markdown", ctype)
        self.assertTrue(name.endswith(".md"))
        self.assertIn("会员权益配置平台", data.decode("utf-8"))
        self.assertNotIn("评审报告", data.decode("utf-8"))

    def test_export_docx_is_a_zip(self):
        start = self.start()
        data, name, ctype = server.chat_export(start["chat_id"], "", "docx")
        self.assertTrue(name.endswith(".docx"))
        self.assertEqual(data[:2], b"PK", "docx 必须是 zip 容器")
        self.assertIn("wordprocessingml", ctype)

    def test_export_unknown_version_raises(self):
        start = self.start()
        with self.assertRaises(ValueError):
            server.chat_export(start["chat_id"], "99", "md")


if __name__ == "__main__":
    unittest.main()
