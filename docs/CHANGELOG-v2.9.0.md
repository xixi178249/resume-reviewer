# v2.9.0 · 按岗位 JD 定向改简历

- 日期：2026-12-11
- 规则版本：v1.8（评分口径没动；JD 只影响「怎么改写」和「覆盖度提示」，不改权重）
- 触发：只有「按通用标准打分 + 按你说的一处一处改」，没有「按这个岗重排」。
  用户拿到一份 78 分的简历，仍然不知道投这个岗该先改哪三句。

## 一句话

粘贴目标岗位 JD（或粘招聘页链接抓正文），工具给出**最多 12 条**「这句改成什么、为什么、用上了哪个 JD 词」，
你勾一条它才写一条；写进去就重评并报分差，随时回退，随时导出 .md / .docx。

## 做了什么

### 1. 工作台多一块 JD 卡（`web/chat.html`）

| 控件 | 作用 |
| --- | --- |
| JD 文本框 | 粘 JD 正文，≥80 字才认；存在 `sessionStorage` 里，刷新不丢 |
| 「抓正文」 | 粘招聘页链接，服务端抓公开页面并抽出正文（见 §3） |
| 「用这份 JD 重评」 | 换 JD → 重评**当前版本**，不新建版本，直接报 `分数 before → after` |
| 「按 JD 出改写」 | 出改动清单；没有 Key 时只出缺口清单，不假装会写句子 |

JD 卡与对话框分开：这里是「按岗位重排」，聊天是「按你说的一处一处改」。
两条路径混进同一个输入框，用户分不清刚那句话是在问 JD 还是在改稿。

### 2. 改动卡（默认不替你认领事实）

每条卡片四块：勾选框 + 原文/新文对照 + 「为什么」+ 用上的 JD 词。
- **改事实强度的（权限升级、补数字、改范围）默认不勾**，卡上标「需你确认」，采用前要自己点。
- 数字/权属守卫沿用 `check_output.fact_issues`：`负责 → 主导` 这类会被拦下或标红。
- 缺数据只能留 `[待补充：口径]`，在正文与卡片里都渲染成黄底虚线（`mark.ph`），
  一眼能看出「这是要你填的空」而不是已写好的事实。有未填占位符就 `TAILOR_NEEDS_FILL` 先拦住。

### 3. 抓招聘页（`scripts/jd_fetch.py`）

只抓公开页面，规矩写在代码里：

| 项 | 值 |
| --- | --- |
| 协议 | 只 `http` / `https` |
| 端口 | 80 / 443 / 8080 / 8443 |
| 目标地址 | 每一跳都重新解析 DNS，私网 / 回环 / 链路本地 / 组播 / 保留段一律拒（`JD_BLOCKED`） |
| 跳转 | 最多 3 跳，每跳都过同一套校验（防 DNS rebinding 与 302 绕内网） |
| 体积 | ≤ 512 KB，超了 `JD_TOO_BIG` |
| 时长 | 10 秒 |
| 抽取 | `main`/`article` 优先 → `body`；去 script/style/nav/footer；`<li>` 转「· 」；标题取 `<title>`，空则取首个 `<h1>` |
| 入库 | **不落盘**：抓完只回给浏览器，服务端不留第三方页面内容 |

### 4. 版本链（`scripts/chat_engine.py`）

| 动作 | 版本行为 |
| --- | --- |
| 换 JD（`/api/chat/jd`） | 重评当前版本，**不新增版本**；返回 `score/before/delta/keywords/coverage` |
| 采纳定向改动（`/api/chat/tailor/apply`） | 新增一版，`source="tailor"`，meta 记 `applied_change_ids`、`fills`、`jd_sha256` |
| 回退（`/api/chat/restore`） | 新增一版，`source="restore"`，meta 记 `from_version`；旧版本全留 |
| 导出（`GET /api/chat/export`） | `kind=md|docx`，文件名 `{姓名}-定向版-v{版本}.{md|docx}` |

`.docx` 由 `scripts/resume_docx.py` 直接排**简历正文**（A4、四边 2cm、10.5pt、行距 1.15、
`- ` 开头转项目符号），不是把评审报告套一层 Word——之前只有「报告 docx」，投递时用不上。

### 5. 关键词与覆盖度（`scripts/jd_keywords.py`）

放弃纯 n-gram（会切出「熟悉大模」「岗位要求」这类碎片），改成三层：
① 240 词的领域词表（产品/运营/增长/商业/技术）；② 英文与数字词（`SQL`、`A/B`、`LLM`）；
③ 词表外重复 ≥3 次的 2~4 字片段。`compare()` 给 `hits / gaps / coverage`，
界面用绿「有 · 」黄「缺 · 」两种 chip 显示。

### 6. 顺手修掉的旧 bug

`scripts/check_output.py:1126 ownership_upgrade()` 原先要求原文句也有动词，
原文写成「项目：会员权益配置平台，把…」时 `vo=""`，模型改成「主导…」反而**不报升级**。
改成只比动词强度，原文没动词时返回值写作 `没说→主导`。影响 `quality_gate`、`patch_protocol`、`run_eval`，
全量测试仍全绿。

## 新增接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/chat/jd` | 换 JD 并重评当前版本 |
| POST | `/api/chat/tailor` | 出定向改动清单（无 Key → `mode:"rules"` + checklist） |
| POST | `/api/chat/tailor/apply` | 采纳勾选的改动，可带 `fills` 填占位符 |
| POST | `/api/chat/restore` | 把某一版设为当前（新增版本，不覆盖） |
| GET | `/api/chat/export` | `version` + `kind=md|docx` 下载 |
| POST | `/api/jd/fetch` | 抓招聘页正文（20 次/时/IP，独立额度） |

错误码：`TAILOR_NEEDS_JD` / `TAILOR_JD_TOO_SHORT` / `TAILOR_FORMAT` / `TAILOR_NO_MATCH` /
`TAILOR_EMPTY` / `TAILOR_NEEDS_FILL` / `NOTHING_APPLIED` / `VERSION_NOT_FOUND` /
`JD_URL_BAD` / `JD_BLOCKED` / `JD_NOT_HTML` / `JD_TOO_BIG` / `JD_FETCH_FAIL` / `JD_TOO_SHORT`。

## 验证

- 新套件 4 个：`jd-keywords`（11）、`tailor-protocol`（16）、`jd-fetch`（14）、`chat-tailor`（15）。
- `test_web_copy.py` 加 `JdTailorCopyTest`（5 条）：JD 卡与按钮在、无 Key 的话当场说清、
  占位符高亮、导出走附件路由、批量勾选读的是 `data-role`（不是 `role`）。
- 全量 `python scripts/run_tests.py`：**40 个套件 / 880 条断言全绿**；`test_web_copy.py` 74 条全绿。
- `selfcheck --base`：新增 F15.1~F15.7（覆盖度、换 JD 不造版本、无 Key 只出清单、短 JD 拒绝、
  `.md` 是简历正文、`.docx` 是 zip、回退同版报 `NOTHING_CHANGED`），共 50 条：**PASS 50 / FAIL 0**。
- 线上（`https://resume-reviewer-x3pf.onrender.com`，规则模式、不带 Key）：
  - `/api/health` → `version 2.9.0`；`/changelog` 首条 v2.9.0；`/chat` 有 `#jdCard`。
  - `/api/chat/jd` 把 168 字 JD 挂上去：`score 47 → 47`（delta 0）、`coverage 0.29`，
    hits `["SQL","A/B"]`、gaps `["数据分析","大模型","评测集","跨部门","Prompt"]`。
  - `/api/chat/tailor` → `mode:"rules"`、`changes:[]`、checklist 1 条（`{kind:"keywords", title, detail, fix}`）。
  - `/api/chat/tailor/apply` 传不存在的 id → `TAILOR_EMPTY`（不会被当成「那就全改」）。
  - `export?kind=md` 433B 正文（含「李雷」「求职意向」、不含「评审报告」）；`kind=docx` 37111B、以 `PK` 开头。
  - `/api/jd/fetch` 打 `http://127.0.0.1:8000/x` → `JD_BLOCKED`；`file:///etc/passwd` → `JD_URL_BAD`。
  - 390×844 实机尺寸：`scrollWidth 390`（无横向滚动）、JD 卡 372 宽、展开后 287 高、
    `#jd` 348×76、`#btnTailor` 命中自身、`header position static`。

### 联调时抓到的两个真问题

1. `web/chat.html` 批量勾选查的是 `input[role=pick]`，而勾选框写的是 `dataset.role='pick'`
   （`data-role`）——选择器永远为空，「采纳勾选的」会提交空 ids 且界面不报错。
   已全部改为 `input[data-role=pick]`，并在 `test_web_copy.py` 钉住。
2. `jd_keywords` 早期版本会把「大模」「模型」和「大模型」并列输出；加 `_drop_contained()`
   丢弃被更长中文词包含的短词（`SQL`/`MySQL` 这类英文保留）。

## 没做的

- **不做多 JD 并列对比**：一次只按一个岗改。同时挂三个岗会得到三份互不兼容的简历，人反而不知道该投哪份。
- **不自动把 JD 词塞进简历**：所有改动必须逐条勾选。自动注入是「看起来匹配、一问就露」的最短路径。
- **不缓存抓到的 JD**：第三方页面内容不在服务端留存，抓完即走。
- **不改评分权重**：JD 命中率不参与总分。它只影响改写建议与「缺什么词」的提示；
  把 JD 匹配塞进总分会让分数变成「像不像这份 JD」，而不是「这份简历本身好不好」。
