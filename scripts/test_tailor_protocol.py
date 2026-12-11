"""定向改写的协议层：模型说什么都要先过这里，过不了就一条都不改。

三条底线：
- 引文定位不到就丢（不许猜位置），并在 dropped 里说清为什么；
- 事实强度升级（负责→主导）标成「需你确认」，默认不勾；
- 占位符 [待补充：…] 必须能被数出来，否则用户会带着占位符直接投出去。
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import patch_protocol  # noqa: E402
import tailor_protocol  # noqa: E402

TEXT = """求职意向：产品经理
项目：会员权益配置平台，把权益规则从硬编码迁到配置中心，活动上线从 3 天缩短到 4 小时
技能：SQL、Python、Axure
"""


def payload(changes, summary="这次把顺序调了一下"):
    return json.dumps({"summary": summary, "changes": changes}, ensure_ascii=False)


class ParseTest(unittest.TestCase):
    def test_fenced_json_is_accepted(self):
        raw = "```json\n" + payload([
            {"quote": "技能：SQL、Python、Axure", "new_text": "技能：SQL、Python、Axure、Prompt",
             "why": "JD 里要 Prompt", "keywords": ["Prompt"]},
        ]) + "\n```"
        summary, changes, problems = tailor_protocol.parse(raw)
        self.assertEqual(summary, "这次把顺序调了一下")
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["keywords"], ["Prompt"])
        self.assertEqual(problems, [])

    def test_bare_array_is_accepted(self):
        raw = json.dumps([
            {"quote": "技能：SQL、Python、Axure", "new_text": "技能：SQL、Python", "why": ""},
        ], ensure_ascii=False)
        summary, changes, _ = tailor_protocol.parse(raw)
        self.assertEqual(summary, "")
        self.assertEqual(len(changes), 1)

    def test_bad_item_is_dropped_but_good_ones_survive(self):
        raw = payload([
            {"new_text": "没有 quote"},
            {"quote": "技能：SQL、Python、Axure", "new_text": "技能：SQL"},
        ])
        _, changes, problems = tailor_protocol.parse(raw)
        self.assertEqual(len(changes), 1)
        self.assertTrue(any("第 1 条" in p for p in problems), problems)

    def test_too_many_changes_are_truncated(self):
        items = [{"quote": "技能：SQL、Python、Axure", "new_text": f"技能 v{i}"} for i in range(20)]
        _, changes, problems = tailor_protocol.parse(payload(items))
        self.assertEqual(len(changes), tailor_protocol.MAX_CHANGES)
        self.assertTrue(any(str(tailor_protocol.MAX_CHANGES) in p for p in problems), problems)

    def test_overlong_quote_is_rejected(self):
        raw = payload([{"quote": "长" * (patch_protocol.MAX_QUOTE + 1), "new_text": "x"}])
        with self.assertRaises(tailor_protocol.TailorFormatError):
            tailor_protocol.parse(raw)

    def test_all_bad_raises(self):
        with self.assertRaises(tailor_protocol.TailorFormatError):
            tailor_protocol.parse(payload([{"quote": "", "new_text": "x"}]))

    def test_not_json_raises(self):
        with self.assertRaises(tailor_protocol.TailorFormatError):
            tailor_protocol.parse("我觉得你应该把项目往前放")


class ToPatchesTest(unittest.TestCase):
    def test_located_change_becomes_patch(self):
        _, changes, _ = tailor_protocol.parse(payload([
            {"quote": "技能：SQL、Python、Axure", "new_text": "技能：SQL、Python、Axure、Prompt",
             "why": "补 JD 词", "keywords": ["Prompt"]},
        ]))
        patches, dropped = tailor_protocol.to_patches(TEXT, changes)
        self.assertEqual(dropped, [])
        self.assertEqual(len(patches), 1)
        self.assertEqual(patches[0].id, "t1")
        self.assertEqual(patches[0].category, "content")

    def test_unknown_quote_is_dropped_with_reason(self):
        _, changes, _ = tailor_protocol.parse(payload([
            {"quote": "我在字节跳动做过三年产品", "new_text": "我在字节跳动做过四年产品"},
        ]))
        patches, dropped = tailor_protocol.to_patches(TEXT, changes)
        self.assertEqual(patches, [])
        self.assertEqual(len(dropped), 1)
        self.assertIn("找不到", dropped[0]["reason"])

    def test_ownership_upgrade_needs_confirmation(self):
        _, changes, _ = tailor_protocol.parse(payload([
            {"quote": "项目：会员权益配置平台，把权益规则从硬编码迁到配置中心，活动上线从 3 天缩短到 4 小时",
             "new_text": "主导会员权益配置平台的权益规则迁移，把硬编码迁到配置中心，活动上线从 3 天缩短到 4 小时"},
        ]))
        patches, _ = tailor_protocol.to_patches(TEXT, changes)
        self.assertEqual(len(patches), 1)
        self.assertTrue(patches[0].needs_user_confirm, "负责→主导是权属升级，必须让用户确认")

    def test_placeholder_is_flagged(self):
        _, changes, _ = tailor_protocol.parse(payload([
            {"quote": "活动上线从 3 天缩短到 4 小时",
             "new_text": "活动上线从 3 天缩短到 4 小时，覆盖 [待补充：日活] 用户"},
        ]))
        patches, _ = tailor_protocol.to_patches(TEXT, changes)
        self.assertTrue(tailor_protocol.needs_fill(patches[0]))
        pending = tailor_protocol.pending_fills(patches)
        self.assertEqual(len(pending), 1)
        self.assertIn("待补充", pending[0])

    def test_layout_only_change_is_marked_layout(self):
        _, changes, _ = tailor_protocol.parse(payload([
            {"quote": "技能：SQL、Python、Axure", "new_text": "技能： SQL、Python、Axure"},
        ]))
        patches, _ = tailor_protocol.to_patches(TEXT, changes)
        self.assertEqual(patches[0].category, "layout")

    def test_dicts_carry_ui_fields(self):
        _, changes, _ = tailor_protocol.parse(payload([
            {"quote": "技能：SQL、Python、Axure", "new_text": "技能：SQL、Python、Axure、Prompt",
             "why": "补词", "keywords": ["Prompt", "SQL"]},
        ]))
        patches, _ = tailor_protocol.to_patches(TEXT, changes)
        rows = tailor_protocol.to_dicts(patches, TEXT)
        row = rows[0]
        for key in ("id", "quote", "new_text", "why", "category",
                    "needs_user_confirm", "keywords", "needs_fill", "issues"):
            self.assertIn(key, row)
        self.assertEqual(row["keywords"], ["Prompt", "SQL"])
        self.assertFalse(row["needs_fill"])


class ChecklistTest(unittest.TestCase):
    def test_keyword_gap_comes_first(self):
        items = tailor_protocol.checklist(None, ["大模型", "评测集"])
        self.assertEqual(items[0]["kind"], "keywords")
        self.assertIn("大模型", items[0]["detail"])

    def test_checklist_is_capped(self):
        doc = {"issues": [{"where": f"段{i}", "problem": "没有数字", "fix": "补数字"} for i in range(20)]}
        items = tailor_protocol.checklist(doc, ["x"])
        self.assertLessEqual(len(items), 6)

    def test_no_gaps_no_issues_is_empty(self):
        self.assertEqual(tailor_protocol.checklist({"issues": []}, []), [])


if __name__ == "__main__":
    unittest.main()
