const task = await taskSpace("P2 chat width2");
const page = task.page("p1");
await page.cdp("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
await page.goto("http://127.0.0.1:8931/chat", { timeout: 60000 });
await new Promise(r => setTimeout(r, 1500));
console.log("M2 " + JSON.stringify(await page.evaluate(() => {
  const g = el => { const r = el.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)]; };
  const app = document.querySelector(".app");
  const cols = Array.from(document.querySelectorAll(".col")).map(el => ({ cls: el.className, rect: g(el), minW: getComputedStyle(el).minWidth }));
  const h2s = Array.from(document.querySelectorAll("h2")).map(el => ({ txt: (el.innerText||"").slice(0,12), rect: g(el), pos: getComputedStyle(el).position, z: getComputedStyle(el).zIndex }));
  const b = document.body, de = document.documentElement;
  return { appRect: g(app), appMinW: getComputedStyle(app).minWidth, appCols: getComputedStyle(app).gridTemplateColumns,
           bodyMinW: getComputedStyle(b).minWidth, bodyW: g(b), htmlMinW: getComputedStyle(de).minWidth,
           cols, h2s: h2s.filter(h => h.rect[0] < 370 && h.rect[0] + h.rect[2] > 272 && h.rect[1] < 212 && h.rect[1] + h.rect[3] > 182) };
})));
await page.cdp("Emulation.clearDeviceMetricsOverride", {});
console.log("DONE");
