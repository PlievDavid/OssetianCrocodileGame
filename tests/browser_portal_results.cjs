// Start the local-only tests/serve_results_fixture.py before running this smoke test.
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require(process.env.PLAYWRIGHT_PATH ||
  path.resolve(__dirname, "../output/playwright/runner/node_modules/playwright"));
const base = process.argv[2] || "http://127.0.0.1:5092";
if (new URL(base).hostname !== "127.0.0.1") throw Error("Use the local synthetic fixture only");

(async () => {
  const browser = await chromium.launch(process.env.CROCODILE_CHROMIUM_EXECUTABLE
    ? {executablePath: process.env.CROCODILE_CHROMIUM_EXECUTABLE} : {});
  const errors = [];
  try {
    const pages = [];
    for (const [id, hint, width] of [["alice","Баллы на Рудзынге: 5",1280],["bob","Баллы на Рудзынге: 0",768],["guest","Гость · без рейтинга",390]]) {
      const ctx = await browser.newContext({viewport:{width,height:820}});
      const p = await ctx.newPage(); p.setDefaultTimeout(7500);
      p.on("pageerror", e => errors.push(e.message));
      await p.goto(base + "/start?sessionId=" + id);
      await p.waitForFunction(t => document.getElementById("name-hint").textContent === t, hint);
      pages.push(p);
    }
    const [a,b,g] = pages;
    await a.locator("#open-create").click();
    await a.locator("#create-submit").click();
    await a.locator("#lobby-code").waitFor();
    const code = await a.locator("#lobby-code").innerText();
    await g.locator("#player-name").fill("Гость");
    for (const p of [b,g]) {
      await p.locator("#open-join").click();
      await p.locator("#room-code-input").fill(code);
      await p.locator("#join-submit").click();
      await p.locator("#lobby-code").waitFor();
    }
    await a.locator("#start-game").click();
    for (const artist of pages) {
      const first = artist.locator("#word-options button").first();
      await first.waitFor();
      const word = await first.textContent(); await first.click();
      for (const p of pages.filter(p => p !== artist)) {
        const input = p.locator("#guess-input");
        await input.fill(word); await p.locator("#guess-submit").click();
      }
    }
    const status = (p, value) => p.waitForFunction(t =>
      !document.getElementById("portal-result").hidden &&
      document.getElementById("portal-result-status").textContent.includes(t), value);
    await status(b, "Результат сохранён на портале: 6");
    await status(a, "не подтвердил"); await status(g, "6 балл");
    await a.locator("#rematch").click();
    await g.locator("#screen-game").waitFor();
    assert(await g.locator("#portal-login-form").isVisible());
    await g.locator("#leave-game").click();
    await g.locator("#screen-home").waitFor();
    await g.reload(); await status(g, "6 балл");
    await g.locator("#portal-login").fill("guest_login");
    await g.locator("#portal-password").fill("good");
    await g.locator("#portal-login-submit").click();
    await status(g, "Результат сохранён на портале: 6");
    assert.equal(await g.locator("#player-name").inputValue(), "Алан");
    await g.locator("#portal-dismiss").click();
    assert(await g.locator("#portal-result").isHidden());
    await g.reload();
    await g.waitForFunction(() => document.getElementById("player-name").value === "Алан");
    assert(await g.locator("#portal-result").isHidden());
    await a.locator("#retry-result").click();
    await a.waitForFunction(() => document.getElementById("retry-result").hidden);
    await status(a, "не подтвердил");
    await a.reload(); await status(a, "не подтвердил");
    assert(await a.locator("#retry-result").isHidden());
    assert.deepEqual(errors, []);
    console.log("PASS C5: real three-player game, rematch, room exit, guest reload/login, retained profile, uncertain write, safe partial retry and reload");
  } finally { await browser.close(); }
})().catch(err => {console.error(err); process.exitCode = 1;});
