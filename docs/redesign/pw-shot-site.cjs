// 真页面截图：file:// 打开 web/*.html，或直接传 http(s) URL；1440 与 390 各一张
const { chromium } = require("D:/tmp/pw/node_modules/playwright-core");
const path = require("path");
const CHROME = "C:/Program Files/Google/Chrome/Application/chrome.exe";
const ROOT = path.resolve(__dirname, "../..");
const SIZES = [{ w: 1440, h: 980 }, { w: 390, h: 844 }];
const TARGETS = process.argv.slice(2);
const toUrl = (p) => (/^https?:/.test(p) ? p : "file:///" + path.join(ROOT, p).split(path.sep).join("/"));
const slug = (p, s) => {
  if (/^https?:/.test(p)) {
    const u = new URL(p);
    return (u.pathname.replace(/\//g, "") || "index") + (u.search ? "-in" : "") + "-live-" + s.w;
  }
  return path.basename(p, ".html") + "-live-" + s.w;
};
(async () => {
  const browser = await chromium.launch({ executablePath: CHROME });
  for (const p of TARGETS) {
    for (const s of SIZES) {
      const ctx = await browser.newContext({ viewport: { width: s.w, height: s.h }, deviceScaleFactor: 2 });
      const page = await ctx.newPage();
      await page.goto(toUrl(p), { waitUntil: "load" });
      await page.waitForTimeout(1200);
      const m = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth, sh: document.documentElement.scrollHeight }));
      const out = path.join(ROOT, "docs/redesign/shots", slug(p, s) + ".png");
      // 超长页面（规则页 8000px+）整页截图会超过 8192 上限，只截前 2400px
      if (s.w === 1440 && m.sh > 2400) {
        await page.screenshot({ path: out, clip: { x: 0, y: 0, width: s.w, height: 2400 } });
      } else {
        await page.screenshot({ path: out, fullPage: s.w === 1440 });
      }
      console.log(out, JSON.stringify(m));
      await ctx.close();
    }
  }
  await browser.close();
})();
