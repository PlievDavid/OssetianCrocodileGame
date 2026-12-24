// Run the loopback fixture first: python tests/serve_portal_fixture.py
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const { chromium } = require(process.env.PLAYWRIGHT_PATH ||
  path.resolve(__dirname, "../output/playwright/runner/node_modules/playwright"));
const base = process.argv[2] || "http://127.0.0.1:5091";

(async () => {
  const browser = await chromium.launch(process.env.CROCODILE_CHROMIUM_EXECUTABLE
    ? {executablePath:process.env.CROCODILE_CHROMIUM_EXECUTABLE} : {});
  try {
    const ctx = await browser.newContext({viewport:{width:360,height:640}, hasTouch:true});
    const errors = [], leaked = [];
    async function open(id, hint) {
      const page = await ctx.newPage();
      page.on("pageerror", e => errors.push(e.message));
      page.on("request", r => {
        if (r.headers()["x-api-key"] || (r.headers().referer || "").includes("sessionId=")) leaked.push(r.url());
      });
      await page.goto(base + "/start?sessionId=" + id);
      await page.waitForFunction(t => document.getElementById("name-hint").textContent === t, hint);
      assert.equal(new URL(page.url()).search, "");
      assert(!JSON.stringify(await page.evaluate(() => [Object.entries(sessionStorage),Object.entries(localStorage)]))
        .includes(id));
      return page;
    }
    const a = await open("sample-alan", "Баллы на Рудзынге: 17");
    const b = await open("sample-david", "Баллы на Рудзынге: 0");
    const g = await open("sample-guest", "Гость · без рейтинга");
    const f = await open("down", "Портал недоступен. Можно играть без рейтинга.");
    for (const [page, label] of [[a,"player"],[g,"guest"],[f,"offline"]]) {
      assert(await page.locator("#name-hint").isVisible());
      if (process.env.CROCODILE_COMPACT_CHECK) {
        assert(await page.evaluate(() => document.documentElement.scrollHeight <= innerHeight + 1
          && document.documentElement.scrollWidth <= innerWidth + 1), label + " overflow");
      }
      if (process.env.CROCODILE_PORTAL_SHOTS) {
        const dir = process.env.CROCODILE_PORTAL_SHOTS;
        fs.mkdirSync(dir, {recursive:true});
        await page.locator("#home-form").screenshot({path:path.join(dir,label + ".png")});
      }
    }
    await a.reload();
    await a.waitForFunction(() => document.getElementById("player-name").value === "Алан");
    assert.equal(await b.locator("#player-name").inputValue(), "Давид");
    assert.equal(await a.locator("#player-name").getAttribute("readonly"), "");
    assert.equal(await g.locator("#player-name").getAttribute("readonly"), null);
    await a.locator("#open-create").click();
    await a.locator("#create-submit").click();
    await a.locator("#lobby-code").waitFor();
    const code = await a.locator("#lobby-code").innerText();
    for (const [page, name] of [[b,null],[g,"Гость"],[f,"Без портала"]]) {
      if (name) await page.locator("#player-name").fill(name);
      await page.locator("#open-join").click();
      await page.locator("#room-code-input").fill(code);
      await page.locator("#join-submit").click();
      await page.locator("#lobby-code").waitFor();
    }
    for (const page of [a,b,g,f]) {
      await page.waitForFunction(() => document.querySelectorAll("#player-list li").length === 4);
      const names = await page.locator(".player-name").allTextContents();
      assert.deepEqual(names, ["Алан","Давид","Гость","Без портала"]);
      assert(!(await page.locator("#player-list").innerText()).includes("Баллы"));
    }
    assert.deepEqual(leaked, []);
    assert.deepEqual(errors, []);
    console.log("PASS: same-browser independent tabs, refresh, points 17/0, anonymous/API-down states, four-player room, referrer and key checks");
  } finally { await browser.close(); }
})().catch(err => {console.error(err); process.exitCode = 1;});
