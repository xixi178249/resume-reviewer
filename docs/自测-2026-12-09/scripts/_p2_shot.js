const task = await taskSpace("P2 shots 2");
const page = task.page("p1");
const B = "https://resume-reviewer-x3pf.onrender.com";
const D = "D:/嘻嘻哈哈/vibecoding项目/resume-reviewer/docs/自测-2026-12-09";
async function snap(path, file) {
  await page.goto(B + path, { timeout: 90000 });
  await new Promise(r => setTimeout(r, 2500));
  try { await page.screenshot({ path: D + "/" + file }); console.log("SHOT ok " + file); }
  catch (e) { console.log("SHOT fail " + file + " " + String(e).slice(0, 90)); }
}
await snap("/", "home-desktop.png");
await snap("/rules", "rules-desktop.png");
await snap("/no-such-page-xyz", "404-desktop.png");
await page.cdp("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
await snap("/", "home-mobile.png");
await snap("/chat", "chat-mobile.png");
await page.cdp("Emulation.clearDeviceMetricsOverride", {});
console.log("DONE");
