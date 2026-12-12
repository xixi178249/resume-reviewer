const path = require("path");
const { chromium } = require("D:/tmp/pw/node_modules/playwright-core");

const base = "D:/嘻嘻哈哈/vibecoding项目/resume-reviewer/docs/redesign/shots";
const url = "http://127.0.0.1:8977/";
const files = ["index", "chat", "rules"];

(async () => {
  const browser = await chromium.launch({
    executablePath: "C:/Program Files/Google/Chrome/Application/chrome.exe",
    headless: true,
  });
  for (const f of files) {
    for (const [w, h, tag] of [[1440, 980, "1440"], [390, 844, "390"]]) {
      const ctx = await browser.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 1 });
      const page = await ctx.newPage();
      await page.goto(url + f + ".html", { waitUntil: "load" });
      await page.waitForTimeout(250);
      const m = await page.evaluate(() => ({ iw: innerWidth, sw: document.documentElement.scrollWidth }));
      await page.screenshot({ path: path.join(base, `${f}-${tag}.png`), fullPage: tag === "390" ? false : true });
      console.log(f, tag, JSON.stringify(m));
      await ctx.close();
    }
  }
  await browser.close();
})();
