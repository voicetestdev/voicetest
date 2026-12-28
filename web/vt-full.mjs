import { chromium } from "@playwright/test";
const b = await chromium.launch({ channel: "chrome" });
for (const vp of [{ width: 1280, height: 800 }, { width: 390, height: 844 }]) {
  const p = await b.newPage({ viewport: vp });
  await p.goto("http://127.0.0.1:4111/", { waitUntil: "load" });
  await p.evaluate(async () => { for (let y = 0; y < document.body.scrollHeight; y += 400) { scrollTo(0, y); await new Promise(r => setTimeout(r, 120)); } scrollTo(0, 0); });
  await p.waitForTimeout(6000);
  console.log(vp.width, await p.evaluate(() => document.body.scrollHeight));
  await p.screenshot({ path: `/tmp/vt-full-${vp.width}.png`, fullPage: true });
  await p.close();
}
await b.close();
