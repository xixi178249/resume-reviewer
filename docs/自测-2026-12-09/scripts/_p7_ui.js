const BASE = "http://127.0.0.1:8961";
const JD = "AI 产品经理（大模型应用）。职责：负责大模型应用的产品设计；搭建评测集与指标口径；与算法、工程协作推进落地。要求：熟悉 Prompt 设计与评测方法；有数据分析能力（SQL）；有从 0 到 1 的经验；跨部门沟通。";

async function start() {
  const res = await fetch(BASE + "/api/chat/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      text: "姓名：李小明\n电话：13800000000\n求职意向：产品经理\n教育：某大学 信息管理 本科 2021 届\n项目：会员权益配置平台，把权益规则从硬编码迁到配置中心，活动上线从 3 天缩短到 4 小时\n技能：SQL、Python、Axure、数据分析",
      job: "AI 产品经理",
      mode: "local",
    }),
  });
  return res.json();
}

const started = await start();
if (!started.ok) throw new Error("start failed: " + JSON.stringify(started));

const page = await (await taskSpace("p7-tailor")).newPage();
await page.goto(BASE + "/chat?chat_id=" + started.chat_id, { waitUntil: "domcontentloaded" });
await new Promise((r) => setTimeout(r, 2500));

const before = await page.evaluate(() => ({
  err: window.__err || null,
  hasJd: !!document.querySelector("#btnJdToggle"),
  meta: (document.querySelector("#jdMeta") || {}).textContent,
  doc: (document.querySelector("#doc") || {}).textContent.slice(0, 40),
}));

const filled = await page.evaluate((jd) => {
  document.querySelector("#btnJdToggle").click();
  const box = document.querySelector("#jd");
  box.value = jd;
  box.dispatchEvent(new Event("input", { bubbles: true }));
  document.querySelector("#btnJdSave").click();
  return { bodyShown: document.querySelector("#jdBody").style.display !== "none" };
}, JD);

async function waitFor(fn, ms = 60000) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    const v = await page.evaluate(fn);
    if (v) return v;
    await new Promise((r) => setTimeout(r, 800));
  }
  return null;
}

const jdSaved = await waitFor(() => {
  const chips = document.querySelector("#jdChips");
  const b = document.querySelector("#banner");
  return (chips && chips.children.length) ? {
    chips: Array.from(chips.children).map(c => c.textContent),
    banner: b ? b.textContent : "",
    bannerCls: b ? b.className : "",
    meta: document.querySelector("#jdMeta").textContent,
    status: document.querySelector("#status").textContent,
  } : null;
});

await page.evaluate(() => document.querySelector("#btnTailor").click());
const tailored = await waitFor(() => {
  const p = document.querySelector("#tailorPanel");
  if (!p || !p.children.length) return null;
  return {
    head: (p.querySelector(".thead") || {}).textContent,
    cards: Array.from(p.querySelectorAll(".tcard")).map(c => ({
      cid: c.dataset.cid,
      checked: !!c.querySelector("input[role=pick]")?.checked,
      newText: (c.querySelector(".new") || {}).textContent.slice(0, 40),
      tags: Array.from(c.querySelectorAll(".tag")).map(t => t.textContent),
    })),
    todos: Array.from(p.querySelectorAll(".todo li")).map(li => li.textContent.slice(0, 60)),
    hasAllBtn: !!document.querySelector("#btnTailorAll"),
  };
});

const acts = await page.evaluate(() => {
  const b = document.querySelector("#btnRestore");
  const md = document.querySelector("#btnExportMd");
  return { restoreText: b.textContent, restoreDisabled: b.disabled, mdDisabled: md.disabled };
});

console.log(JSON.stringify({ before, filled, jdSaved, tailored, acts }, null, 2));
await page.close();
