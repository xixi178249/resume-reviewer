const space = await taskSpace("mobile");
const page = await space.newPage();
await page.cdp("Emulation.setDeviceMetricsOverride", {
  width: 390, height: 844, deviceScaleFactor: 1, mobile: true,
});
await page.goto("http://127.0.0.1:8931/chat", { waitUntil: "domcontentloaded" });
await new Promise(r => setTimeout(r, 1200));
const out = await page.evaluate(() => {
  const app = document.querySelector(".app");
  const btn = document.querySelector("#btnEdit");
  const de = document.documentElement;
  const cs = app ? getComputedStyle(app) : null;
  let hit = null, rect = null, stack = null;
  if (btn) {
    rect = btn.getBoundingClientRect();
    const cx = rect.left + rect.width / 2, cy = rect.top + rect.height / 2;
    const el = document.elementFromPoint(cx, cy);
    hit = el ? (el.tagName + (el.id ? "#" + el.id : "") + "." + (el.className || "")) : null;
    stack = document.elementsFromPoint(cx, cy).slice(0, 4).map(e => e.tagName + (e.id ? "#" + e.id : ""));
  }
  return {
    innerWidth: window.innerWidth,
    clientWidth: de.clientWidth,
    scrollWidth: de.scrollWidth,
    bodyWidth: document.body.getBoundingClientRect().width,
    gridTemplateColumns: cs ? cs.gridTemplateColumns : null,
    btnRect: rect ? [Math.round(rect.left), Math.round(rect.top), Math.round(rect.width), Math.round(rect.height)] : null,
    btnHit: hit,
    btnStack: stack,
    btnSelfHit: !!(btn && document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2) === btn),
    headerPosition: getComputedStyle(document.querySelector("header")).position,
  };
});
console.log(JSON.stringify(out, null, 2));
await page.close();
