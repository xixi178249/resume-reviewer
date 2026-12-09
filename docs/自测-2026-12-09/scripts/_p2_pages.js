// P2 线上页面矩阵：6 页 × 2 视口。只读观测，不提交表单。
const task = await taskSpace("P2 live page matrix");
const page = task.page("p1");
const BASE = "https://resume-reviewer-x3pf.onrender.com";
const PAGES = ["/", "/chat", "/rules", "/privacy", "/changelog", "/no-such-page-xyz"];
const VIEWPORTS = [
  { name: "desktop", width: 1440, height: 900, mobile: false, scale: 1 },
  { name: "mobile", width: 390, height: 844, mobile: true, scale: 2 },
];
const out = [];

async function metrics() {
  return await page.evaluate(() => {
    const vw = window.innerWidth, vh = window.innerHeight;
    const doc = document.documentElement;
    const overflowX = doc.scrollWidth - vw;
    const interactive = Array.from(document.querySelectorAll("button, a[href], select, input, textarea"))
      .filter(el => {
        const r = el.getBoundingClientRect();
        const st = getComputedStyle(el);
        return r.width > 4 && r.height > 4 && st.visibility !== "hidden" && st.display !== "none" && st.opacity !== "0";
      });
    const covered = [];
    const small = [];
    for (const el of interactive) {
      const r = el.getBoundingClientRect();
      if (r.bottom < 0 || r.top > vh * 3) continue;
      const cx = Math.min(Math.max(r.left + r.width / 2, 0), vw - 1);
      const cy = Math.min(Math.max(r.top + r.height / 2, 0), vh - 1);
      const hit = document.elementFromPoint(cx, cy);
      if (hit && hit !== el && !el.contains(hit) && !hit.contains(el)) {
        covered.push({ tag: el.tagName, text: (el.innerText || el.value || el.placeholder || "").trim().slice(0, 24), by: (hit.tagName + "." + (hit.className || "")).slice(0, 48) });
      }
      const fs = parseFloat(getComputedStyle(el).fontSize) || 0;
      if (fs && fs < 12) small.push({ tag: el.tagName, fs, text: (el.innerText || "").trim().slice(0, 20) });
    }
    const fixed = Array.from(document.querySelectorAll("*")).filter(el => {
      const st = getComputedStyle(el);
      const r = el.getBoundingClientRect();
      return (st.position === "fixed" || st.position === "sticky") && r.width * r.height > vw * vh * 0.08;
    }).map(el => ({ tag: el.tagName, cls: (el.className || "").toString().slice(0, 40), pos: getComputedStyle(el).position, area: Math.round(el.getBoundingClientRect().width * el.getBoundingClientRect().height) }));
    return {
      url: location.pathname, title: document.title,
      vw, vh, overflowX,
      interactive: interactive.length, covered: covered.slice(0, 12), coveredCount: covered.length,
      smallText: small.slice(0, 8), smallCount: small.length,
      fixed,
      h1: (document.querySelector("h1") || {}).innerText || "",
      tables: document.querySelectorAll("table").length,
      brokenImgs: Array.from(document.images).filter(i => i.complete && i.naturalWidth === 0).length,
      horizontalScrollable: doc.scrollWidth > vw + 2,
    };
  });
}

for (const vp of VIEWPORTS) {
  await page.cdp("Emulation.setDeviceMetricsOverride", { width: vp.width, height: vp.height, deviceScaleFactor: vp.scale, mobile: vp.mobile });
  for (const path of PAGES) {
    let rec = { viewport: vp.name, path };
    try {
      const resp = await page.goto(BASE + path, { timeout: 90000, waitUntil: "load" });
      await page.waitForFunction(() => document.readyState === "complete", undefined, { timeout: 30000 });
      rec.status = resp && resp.status ? resp.status : null;
      rec = Object.assign(rec, await metrics());
    } catch (e) {
      rec.error = String(e).slice(0, 200);
    }
    out.push(rec);
    console.log("REC " + JSON.stringify(rec));
  }
}
await page.cdp("Emulation.clearDeviceMetricsOverride", {});
console.log("DONE " + out.length);
