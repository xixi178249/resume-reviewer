const task = await taskSpace("P2 local mobile");
const page = task.page("p1");
const B = "http://127.0.0.1:8931";
const D = "D:/嘻嘻哈哈/vibecoding项目/resume-reviewer/docs/自测-2026-12-09";
await page.cdp("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });

await page.goto(B + "/", { timeout: 60000 });
await new Promise(r => setTimeout(r, 1200));
console.log("LOCAL_HOME " + JSON.stringify(await page.evaluate(() => {
  const drop = document.querySelector(".drop");
  const dr = drop ? drop.getBoundingClientRect() : null;
  const probe = ["#baseUrl", "#model", "#extractBtn", "#navNew"].map(sel => {
    const el = document.querySelector(sel);
    if (!el) return { sel, missing: true };
    const r = el.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return { sel, rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
             hit: hit ? hit.tagName + "." + String(hit.className || "").slice(0, 30) : null,
             hitIsSelf: hit === el || el.contains(hit) };
  });
  return { innerWidth: innerWidth, docScroll: document.documentElement.scrollWidth,
           drop: dr ? { rect: [Math.round(dr.left), Math.round(dr.top), Math.round(dr.width), Math.round(dr.height)],
                        display: getComputedStyle(drop).display, pos: getComputedStyle(drop).position,
                        insideDrop: Array.from(drop.querySelectorAll("input,button")).map(e => e.id || e.tagName) } : null,
           probe };
})));
try { await page.screenshot({ path: D + "/local-home-mobile.png" }); console.log("SHOT home ok"); } catch (e) { console.log("SHOT home fail " + String(e).slice(0, 70)); }

await page.goto(B + "/chat", { timeout: 60000 });
await new Promise(r => setTimeout(r, 1200));
console.log("LOCAL_CHAT " + JSON.stringify(await page.evaluate(() => {
  const hd = document.querySelector("header");
  const hr = hd ? hd.getBoundingClientRect() : null;
  const btn = Array.from(document.querySelectorAll("button")).find(b => (b.innerText || "").includes("自己改这一版"));
  let hit = null, btnRect = null;
  if (btn) {
    const r = btn.getBoundingClientRect();
    btnRect = [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)];
    const h = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    hit = h ? h.tagName + "." + String(h.className || "").slice(0, 30) : null;
  }
  const wide = Array.from(document.querySelectorAll("*")).map(el => [el, el.getBoundingClientRect()])
    .filter(([, r]) => r.width > innerWidth + 1).slice(0, 5)
    .map(([el, r]) => ({ tag: el.tagName, cls: String(el.className || "").slice(0, 30), w: Math.round(r.width) }));
  return { innerWidth, clientWidth: document.documentElement.clientWidth,
           visualScale: window.visualViewport ? window.visualViewport.scale : null,
           header: hr ? { rect: [Math.round(hr.left), Math.round(hr.top), Math.round(hr.width), Math.round(hr.height)], pos: getComputedStyle(hd).position } : null,
           btnRect, btnHit: hit, wider: wide };
})));
try { await page.screenshot({ path: D + "/local-chat-mobile.png" }); console.log("SHOT chat ok"); } catch (e) { console.log("SHOT chat fail " + String(e).slice(0, 70)); }
await page.cdp("Emulation.clearDeviceMetricsOverride", {});
console.log("DONE");
