const task = await taskSpace("P2 chat width");
const page = task.page("p1");
await page.cdp("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
await page.goto("http://127.0.0.1:8931/chat", { timeout: 60000 });
await new Promise(r => setTimeout(r, 1500));
console.log("M " + JSON.stringify(await page.evaluate(() => {
  const de = document.documentElement;
  const wide = Array.from(document.querySelectorAll("body *")).map(el => [el, el.getBoundingClientRect()])
    .filter(([, r]) => r.width > 391).sort((a, b) => b[1].width - a[1].width).slice(0, 6)
    .map(([el, r]) => ({ tag: el.tagName, id: el.id, cls: String(el.className||"").slice(0,24), w: Math.round(r.width), x: Math.round(r.left) }));
  const btn = document.querySelector("#btnEdit");
  const r = btn.getBoundingClientRect();
  const cx = r.left + r.width/2, cy = r.top + r.height/2;
  const stack = document.elementsFromPoint(cx, cy).slice(0, 5).map(e => e.tagName + "#" + (e.id||"") + "." + String(e.className||"").slice(0,16));
  return { innerWidth, clientWidth: de.clientWidth, scrollW: de.scrollWidth, bodyW: document.body.scrollWidth,
           btnRect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
           btnVisible: r.bottom > 0 && r.top < innerHeight, stack, wide,
           headerH: Math.round(document.querySelector("header").getBoundingClientRect().height) };
})));
await page.cdp("Emulation.clearDeviceMetricsOverride", {});
console.log("DONE");
