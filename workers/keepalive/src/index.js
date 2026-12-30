// Cloudflare Workers Cron：每 10 分钟替 Render 免费实例保活一次。
//
// 为什么用 Worker，而不是 GitHub Actions 的 schedule：
// GitHub 的定时任务会被平台推迟（实测两次间隔可达数小时），而 Worker 的
// Cron 触发器按点执行；也避免 Actions 失败时发 “Run failed” 邮件。
//
// 注意：onrender.com 前面有 Cloudflare 人机校验，普通 curl 偶尔会拿到
// 429 + “Just a moment...”。Worker 这里用浏览器样式的请求头试试；
// 日志里会记下状态码和 cf-mitigated，方便判断是否被挑战挡住。

const DEFAULT_SITE_URL = "https://resume-reviewer-x3pf.onrender.com";

async function probe(env) {
  const base = (env.SITE_URL || DEFAULT_SITE_URL).replace(/\/+$/, "");
  const url = `${base}/api/health`;
  const startedAt = Date.now();
  try {
    const res = await fetch(url, {
      headers: {
        "User-Agent":
          "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 " +
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/json,text/plain,*/*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Cache-Control": "no-cache",
      },
      redirect: "follow",
    });
    const text = await res.text();
    const ok = res.status === 200 && /"ok"\s*:\s*true/.test(text);
    return {
      ok,
      status: res.status,
      ms: Date.now() - startedAt,
      cfMitigated: res.headers.get("cf-mitigated"),
      server: res.headers.get("server"),
      preview: text.replace(/\s+/g, " ").slice(0, 160),
    };
  } catch (err) {
    return { ok: false, error: String(err), ms: Date.now() - startedAt };
  }
}

async function remember(env, kind, result) {
  const record = { kind, at: new Date().toISOString(), ...result };
  if (env.KEEPALIVE_STATE) {
    try {
      await env.KEEPALIVE_STATE.put(
        kind === "cron" ? "last_cron" : "last_manual",
        JSON.stringify(record),
        { expirationTtl: 86400 },
      );
    } catch (err) {
      console.log("keepalive-kv-error", String(err));
    }
  }
  return record;
}

export default {
  async scheduled(controller, env, ctx) {
    const result = await probe(env);
    const record = await remember(env, "cron", { cron: controller.cron, ...result });
    console.log("keepalive", JSON.stringify(record));
  },

  // 手动触发入口（只给带 TRIGGER_KEY 的请求用；没配 secret 时一律 404）。
  async fetch(request, env, ctx) {
    const key = env.TRIGGER_KEY;
    const auth = request.headers.get("authorization") || "";
    if (!key || auth !== `Bearer ${key}`) {
      return new Response("Not found", { status: 404 });
    }
    const result = await probe(env);
    const record = await remember(env, "manual", result);
    let lastCron = null;
    if (env.KEEPALIVE_STATE) {
      try {
        lastCron = JSON.parse((await env.KEEPALIVE_STATE.get("last_cron")) || "null");
      } catch (err) {
        lastCron = { error: String(err) };
      }
    }
    return Response.json({ ...record, lastCron });
  },
};
