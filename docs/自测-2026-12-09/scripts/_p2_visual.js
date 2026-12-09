// P2 视觉取证：截 + 查被遮挡元素到底是什么
const fsmod = await import("node:fs");
const fs = fsmod.default ?? fsmod;
const task = await taskSpace("P2 visual evidence");
const page = task.page("p1");
const BASE = "https://resume-reviewer-x3pf.onrender.com";
const DIR = "D:/嘻嘻哈哈/vibecoding项目/resume-reviewer/docs/自测-2026-12-09";

async function shot(name) {
  const r = await page.screenshot({ path: DIR + "/" + name });
  console.log("SHOT " + name + " " + JSON.stringify(r));
}

async function detail(labels) {
  return await page.evaluate((labels) => {
    const res = [];
    for (const sel of labels) {
      const el = document.querySelector(sel);
      if (!el) { res.push({ sel, missing: true }); continue; }
      const r = el.getBoundingClientRect();
      const st = getComputedStyle(el);
      const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
      const hit = document.elementFromPoint(cx, cy);
      res.push({
        sel, rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
        visible: st.display !== "none" && st.visibility !== "hidden" && st.opacity !== "0",
        pe: st.pointerEvents, z: st.zIndex, disabled: el.disabled === true,
        hit: hit ? hit.tagName + "." + String(hit.className || "").slice(0, 40) : null,
        text: (el.innerText || el.value || "").trim().slice(0, 30),
      });
    }
    return res;
  }, labels);
}

await page.cdp("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
await page.goto(BASE + "/", { timeout: 90000, waitUntil: "load" });
await page.waitForFunction(() => document.readyState === "complete", undefined, { timeout: 30000 });
console.log("MOBILE_HOME " + JSON.stringify(await page.evaluate(() => ({
  innerWidth: window.innerWidth, outer: window.outerWidth, dpr: window.devicePixelRatio,
  visualScale: window.visualViewport ? window.visualViewport.scale : null,
  drops: Array.from(document.querySelectorAll(".drop")).map(d => {
    const r = d.getBoundingClientRect(); const st = getComputedStyle(d);
    return { cls: d.className, rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)], pos: st.position, z: st.zIndex, display: st.display, pe: st.pointerEvents, vis: st.visibility };
  }),
  nextBtns: Array.from(document.querySelectorAll("button")).map(b => ({ t: (b.innerText||"").trim().slice(0,16), id: b.id, rect: [Math.round(b.getBoundingClientRect().left), Math.round(b.getBoundingClientRect().top), Math.round(b.getBoundingClientRect().width), Math.round(b.getBoundingClientRect().height)], hidden: b.offsetParent === null })),
}))));
await shot("mobile-home.png");

await page.goto(BASE + "/chat", { timeout: 90000, waitUntil: "load" });
await page.waitForFunction(() => document.readyState === "complete", undefined, { timeout: 30000 });
console.log("MOBILE_CHAT " + JSON.stringify(await page.evaluate(() => {
  const all = Array.from(document.querySelectorAll("body *"));
  const wide = all.map(el => ({ el, r: el.getBoundingClientRect() })).filter(x => x.r.width > window.innerWidth + 1).slice(0, 6)
    .map(x => ({ tag: x.el.tagName, cls: String(x.el.className || "").slice(0, 40), w: Math.round(x.r.width) }));
  const grid = document.querySelector(".cols") || document.querySelector("main") || document.body;
  return {
    innerWidth: window.innerWidth, dpr: window.devicePixelRatio,
    visualScale: window.visualViewport ? window.visualViewport.scale : null,
    layoutWidth: document.documentElement.clientWidth,
    widerThanViewport: wide,
    gridCls: grid.className, gridCols: getComputedStyle(grid).gridTemplateColumns,
    gridMin: getComputedStyle(grid).minWidth,
    hasEditBtn: !!Array.from(document.querySelectorAll("button")).find(b => (b.innerText||"").includes("自己改这一版")),
  };
})));
await shot("mobile-chat.png");

await page.cdp("Emulation.clearDeviceMetricsOverride", {});
await page.cdp("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
await page.goto(BASE + "/", { timeout: 90000, waitUntil: "load" });
await page.waitForFunction(() => document.readyState === "complete", undefined, { timeout: 30000 });
console.log("DESKTOP_HOME " + JSON.stringify(await detail(["#baseUrl", "#model", "#nextBtn", "#extractBtn", "#reviewBtn"])));
console.log("DESKTOP_STEP " + JSON.stringify(await page.evaluate(() => ({
  step1: document.querySelector("#step1") ? getComputedStyle(document.querySelector("#step1")).display : null,
  step2: document.querySelector("#step2") ? getComputedStyle(document.querySelector("#step2")).display : null,
  sheets: Array.from(document.querySelectorAll(".sheet-empty")).map(e => { const r = e.getBoundingClientRect(); return { rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)], z: getComputedStyle(e).zIndex, pos: getComputedStyle(e).position }; }),
}))));
await shot("desktop-home.png");
console.log("DONE");
