# v2.8.2（2026-12-10）

> 只改一件事：**实例重启之后，别再逼用户重新上传。**
> 规则版本仍是 v1.8，评分口径没动。

## 起因

深度自测里那条 P1-4：`/api/extract` 拿到的会话 14 分钟就失效——免费实例闲置会重启，
内存里的会话跟着清空。用户点评审看到「会话已过期，请重新上传」，
重新上传又要再花一次提取额度：**一次重启白扣两次**。
而正文其实一直躺在浏览器里，根本不需要再传一次。

## 改法（三处）

### 1. 评审：正文带回来就能评

`web/server.py` 新增 `session_for_review(payload)`：先找内存会话；找不到就看请求里
有没有 `text`（≥ `thin.min_chars`）。有就临时组一份会话继续跑，**不写进 `SESSIONS`**；
没有才回 `SESSION_EXPIRED`（`retryable: true`，文案直接告诉用户「再点一次就行」）。

服务端依旧不落盘——隐私页写的「重启即清空」仍然成立，正文是浏览器自己带回来的。

### 2. 额度：先确认有正文可评，再记账

旧顺序是先扣额度再查会话，于是「会话过期」也花掉一次评审。现在处理器在
`allow_request()` 之前先跑 `session_for_review()`：没有正文直接返回 200 +
`SESSION_EXPIRED`，一次额度都不扣。回归测试连点 25 次（上限 20）全部拿到
`SESSION_EXPIRED`，随后带正文的一次立刻成功。

顺带把限流桶再拆细：自带 key 的评审走 `review-byok`、改稿工作台走 `chat`，
各自有各自的 120 次/时，互不占用。

### 3. 页面：把正文真的带回来

- `web/index.html`：评审请求带 `text: CURRENT_RESUME`；「会话过期」的门槛从
  `!SID` 改成 `!SID && !CURRENT_RESUME`——两者都没了才拦人。
- `web/chat.html`：正文存进 `sessionStorage`（`rr_doc_text`），刷新也还在；
  `api()` 遇到 `CHAT_EXPIRED` 会用正文重开一条链再重放这次请求；
  URL 上的旧 `chat_id` 失效时，`ensureChat({ignoreUrl:true})` 用正文重建。

## 验证

```powershell
python scripts/run_tests.py                      # 36 套件 / 818 断言
python -m unittest scripts.test_session_resume   # 7 条专项
```

- 本地端到端：提取 → 杀进程 → 重启 → 不带正文 `SESSION_EXPIRED`、带正文 75 分评审成功、
  旧 `chat_id` 的 `send` 回 `CHAT_EXPIRED`、带正文重开版本链成功。
- 浏览器端到端（ego-browser，1440×900）：开台 v1 68 分 → 杀进程重启 → 刷新 →
  自动重开 `chat_id b3fa9bd5…`、v1 68 分、对话里出现「服务器刚重启过，旧版本链没了；
  已用页面里留着的正文重开一条。」

## 没做

**没有把会话写到磁盘。** 那能一并解决「重启后连 chat_id 都还在」，但等于把简历正文
落盘保存，与隐私页「只存在内存、重启即清空」冲突。这回选的是让浏览器把正文带回来：
用户少传一次，服务端少存一份。
