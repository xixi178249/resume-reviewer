# resume-reviewer-keepalive

Cloudflare Worker，每 10 分钟请求一次
`https://resume-reviewer-x3pf.onrender.com/api/health`，让 Render 免费实例保持醒着。
替代 GitHub Actions 的 `keepalive.yml` 定时任务（GitHub 的 schedule 实测会被推迟数小时）。

## 部署

```powershell
# 在仓库根目录
npx wrangler login
npx wrangler deploy --config workers/keepalive/wrangler.jsonc
```

第一次部署后再设置手动触发用的 secret：

```powershell
"随便一串随机字符串" | npx wrangler secret put TRIGGER_KEY --config workers/keepalive/wrangler.jsonc
```

## 手动触发 / 查看最近一次定时结果

```powershell
curl.exe -H "Authorization: Bearer <TRIGGER_KEY>" https://resume-reviewer-keepalive.xixihe37.workers.dev/
```

返回当前探测结果和 `lastCron`（最近一次定时触发写入 KV 的结果）。
Cron 表达式在 `wrangler.jsonc` 的 `triggers.crons` 里，当前是 `*/10 * * * *`。
`SITE_URL` 变量可改用别的域名。
