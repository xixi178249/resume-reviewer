# v2.7.5：分数卡和报告对不上

v2.7.4 上线后按清单第 2 条复验，发现**只改好了报告，没改好分数卡**：

```
报告顶部：格式未评（需要页面图）
分数卡  ：格式有风险        ← 同一个页面，同一份结果
```

## 根因

徽章文案有两个来源：报告层走 `scripts/review.py::_format_badge()`（知道 `visual_level.known=false` 这一档），
分数卡却直接读接口返回的原始 `format_review.verdict`（`risky`），前端再自己查一张
`FORMAT = {risky:'格式有风险'}` 的表。**同一件事写了两遍规则，就会有一天说两遍不同的话。**

## 改法

- `web/server.py`：两个响应构造点都补 `format_label`（复用 `review_mod._format_badge`，不另写规则）
  与 `format_known`（`visual_level.known is True`），新增 `_format_known(doc)`。
- `web/index.html`：新增 `formatLabel(extra)` / `formatClass(extra)`——优先用服务端给的文案；
  `format_known !== true` 时不给警告色（中性），原始 verdict 的映射只留一处兜底。
- `scripts/test_web_copy.py` 新增 `FormatBadgeConsistencyTest`（4 条）：页面必须用 `format_label`、
  原始映射只许一处、两个响应点都要带字段、规则引擎不带页面图时必须给「未评」。

## 顺手补齐

「1~3 秒」在 v2.7.4 里只删了两处，识别提示 `#stepHint` 与 Key 测试提示里还各留一处，
导致页面上仍有三种时长数字。现在全部改成「通常几秒」，页面上只剩
**1~5 秒（基础评测）** 与 **15~45 秒（大模型）** 两个数。

## 数字

- 测试：**33 套件 / 742 条断言**（v2.7.4 是 738）。
- 真机复验：同一份只在文本框粘贴的简历，分数卡与报告顶部都显示「格式未评（需要页面图）」，
  页面再无「1~3 秒」。
