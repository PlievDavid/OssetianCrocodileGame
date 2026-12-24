const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const PLAYWRIGHT = process.env.CROCODILE_PLAYWRIGHT_PATH || path.resolve(
  __dirname, "../output/playwright/runner/node_modules/playwright"
);
const { chromium } = require(PLAYWRIGHT);
const base = process.argv[2] || "http://127.0.0.1:5000";
const output = path.resolve(__dirname, "../output/playwright/screenshots");
const sizes = [[375, 812], [768, 1024], [1440, 900], [1920, 1080]];

async function screen(page, view, shot = null) {
  const section = page.locator("#screen-" + view);
  await section.waitFor({ state: "visible" });
  assert.ok(await page.evaluate(() =>
    document.documentElement.scrollWidth <= document.documentElement.clientWidth
  ), "Horizontal overflow on " + view + " at " + page.viewportSize().width);
  if (shot) {
    await page.screenshot({
      path: path.join(output, shot + "-" + view + ".png"),
      fullPage: true,
      animations: "disabled",
    });
  }
}

async function ready(page, selector) {
  await page.waitForFunction((s) => {
    const element = document.querySelector(s);
    return element && !element.disabled;
  }, selector);
}

async function count(page, n) {
  await page.waitForFunction((total) =>
    document.querySelectorAll("#player-list > li").length === total, n
  );
}

async function create(page, name, topic = "Животные") {
  await page.locator("#player-name").fill(name);
  await page.locator("#open-create").click();
  await screen(page, "create");
  await page.locator("#topics label").filter({ hasText: topic }).click();
  await ready(page, "#create-submit");
  await page.locator("#create-submit").click();
  await screen(page, "lobby");
  const code = (await page.locator("#lobby-code").innerText()).trim();
  assert.match(code, /^[A-Z]{4}$/);
  return code;
}

async function prepareJoin(page, name, code) {
  await page.locator("#player-name").fill(name);
  await page.locator("#open-join").click();
  await screen(page, "join");
  await page.locator("#room-code-input").fill(code.toLowerCase());
  assert.equal(await page.locator("#room-code-input").inputValue(), code);
  await ready(page, "#join-submit");
}

async function join(page, name, code) {
  await prepareJoin(page, name, code);
  await page.locator("#join-submit").click();
  await screen(page, "lobby");
}

async function assertLobby(page, names) {
  await count(page, names.length);
  const playerList = (await page.locator("#player-list").innerText());
  for (const name of names) {
    assert.ok(playerList.includes(name), "Missing player " + name);
  }
}

async function main() {
  fs.mkdirSync(output, { recursive: true });
  const browser = await chromium.launch({
    ...(process.env.CROCODILE_CHROMIUM_PATH
      ? {executablePath: process.env.CROCODILE_CHROMIUM_PATH}
      : {channel: process.env.CROCODILE_CHROMIUM_CHANNEL || "msedge"}),
    headless: true,
  });
  const errors = [];
  async function context(width = 1440, height = 900, touch = false, wallSkew = 0) {
    const ctx = await browser.newContext({
      viewport: { width, height }, isMobile: touch, hasTouch: touch,
    });
    await ctx.addInitScript(() => {
      Object.defineProperty(navigator, "clipboard", {
        value: { writeText: async (value) => { window.lastTestClipboard = value; } },
      });
    });
    if (wallSkew) await ctx.addInitScript((skew) => {
      const now = Date.now.bind(Date); Date.now = () => now() + skew;
    }, wallSkew);
    const page = await ctx.newPage();
    page.setDefaultTimeout(10000);
    page.on("pageerror", error => errors.push(error.message));
    await page.goto(base);
    return { ctx, page };
  }

  try {
    await require("./match_browser.cjs")({context, create, join, ready});
    if (process.env.CROCODILE_MATCH_ONLY === "1") {
      assert.deepEqual(errors, [], "Unhandled browser errors"); return;
    }
    const host = await context();
    const guest = await context(375, 812, true);
    const third = await context(768, 1024, true);
    const other = await context(1920, 1080);
    const wrong = await context();
    const a = host.page, b = guest.page, c = third.page, d = other.page, e = wrong.page;

    let response = await a.request.get(base + "/api/topics");
    assert.ok(response.ok());
    const topics = await response.json();
    assert.deepEqual(
      topics.map(t => ({keys: Object.keys(t).sort().join(","), id:t.id, name:t.name}))
        .sort((x,y) => x.id.localeCompare(y.id)),
      [
        { keys: "id,name", id: "animals", name: "Животные" },
        { keys: "id,name", id: "objects", name: "Предметы" },
      ],
    );

    const code = await create(a, "Давид");
    await assertLobby(a, ["Давид"]);
    assert.ok(await a.locator("#start-game").isVisible());
    assert.ok(await a.locator("#start-game").isDisabled());
    await a.locator("#copy-code").click();
    await a.waitForFunction((v) => window.lastTestClipboard === v, code);
    console.log("PASS 1 hosting, Animals, four-letter code, copy");

    await join(b, "Алан", code);
    await assertLobby(a, ["Давид", "Алан"]);
    await assertLobby(b, ["Давид", "Алан"]);
    console.log("PASS 2 live two-player roster");

    await join(c, "Ӕлдар", code);
    for (const p of [a, b, c]) await assertLobby(p, ["Давид", "Алан", "Ӕлдар"]);
    assert.ok(await a.locator("#start-game").isVisible());
    assert.ok(await a.locator("#start-game").isEnabled());
    assert.ok(await b.locator("#start-game").isHidden());
    assert.ok(await c.locator("#start-game").isHidden());
    console.log("PASS 3 Unicode third player; only host can start the match");

    const otherCode = await create(d, "Мадина", "Предметы");
    assert.notEqual(otherCode, code);
    await assertLobby(d, ["Мадина"]);
    for (const p of [a, b, c]) {
      assert.equal((await p.locator("#lobby-code").innerText()).trim(), code);
      await assertLobby(p, ["Давид", "Алан", "Ӕлдар"]);
    }
    console.log("PASS 4 separate room, no roster crossover");

    await a.locator("#leave-room").click();
    await screen(a, "home");
    await assertLobby(b, ["Алан", "Ӕлдар"]);
    await assertLobby(c, ["Алан", "Ӕлдар"]);
    await b.locator("#start-game").waitFor({ state: "visible" });
    assert.ok(await c.locator("#start-game").isHidden());
    await assertLobby(d, ["Мадина"]);
    await guest.ctx.close();
    await assertLobby(c, ["Ӕлдар"]);
    await c.locator("#start-game").waitFor({ state: "visible" });
    console.log("PASS 5 host transfer on exit and transport disconnect");

    const absent = ["ZZZZ", "YYYY", "XXXX"].find(v => v !== code && v !== otherCode);
    await prepareJoin(e, "Гость", absent);
    await e.locator("#room-code-input").fill("X1");
    await e.locator("#join-submit").click();
    assert.equal(await e.locator("#room-code-input").getAttribute("aria-invalid"), "true");
    await e.locator("#room-code-input").fill(absent.toLowerCase());
    await e.locator("#join-submit").click();
    await e.waitForFunction(() =>
      /не найдена/i.test(document.querySelector("#notice")?.textContent || "")
    );
    await screen(e, "join");
    await ready(e, "#join-submit");
    console.log("PASS 6 meaningful unknown-room error and retry");

    const recover = await context(768, 1024, true);
    await recover.page.route("**/api/topics", async (route) => {
      await route.fulfill({ status: 503, body: "Temporary test failure" });
    }, { times: 1 });
    await recover.page.locator("#player-name").fill("Повтор загрузки");
    await recover.page.locator("#open-create").click();
    await recover.page.locator("#topic-retry").waitFor({ state: "visible" });
    assert.ok(await recover.page.locator("#create-submit").isDisabled());
    await recover.page.locator("#topic-retry").click();
    await recover.page.locator("#topics label").filter({ hasText: "Животные" }).waitFor();
    await ready(recover.page, "#create-submit");
    await recover.ctx.close();
    console.log("PASS 6b category API failure, locked create, successful retry");

    for (const [width, height] of sizes) {
      const item = await context(width, height, width <= 768);
      const p = item.page, label = width + "x" + height;
      await screen(p, "home", label);
      await p.locator("#open-rules").click();
      await p.locator("dialog[open], [role=dialog]:visible").waitFor({ state: "visible" });
      await p.locator("#close-rules").click();
      await p.locator("dialog[open], [role=dialog]:visible").waitFor({ state: "hidden" });
      await p.locator("#player-name").fill("Проверка " + width);
      await p.locator("#open-join").click();
      await screen(p, "join", label);
      await p.locator("#screen-join [data-back]").click();
      await screen(p, "home");
      await p.reload();
      assert.equal(await p.locator("#player-name").inputValue(), "Проверка " + width);
      await p.locator("#open-create").click();
      await screen(p, "create", label);
      await p.locator("#topics label").filter({ hasText: "Животные" }).click();
      await ready(p, "#create-submit");
      await p.locator("#create-submit").click();
      await screen(p, "lobby", label);
      await item.ctx.close();
      console.log("PASS 7 layouts, rules, back, persisted name at " + label);
    }

    await a.goto(base + "/diagnostics");
    await d.goto(base + "/diagnostics");
    await ready(a, "button");
    await ready(d, "button");
    await a.locator("button").click();
    await a.waitForFunction(() => /^[a-f0-9]{32}$/.test(
      document.querySelector("output").textContent
    ));
    const probe = await a.locator("output").innerText();
    await d.waitForFunction((v) =>
      document.querySelector("output").textContent === v, probe
    );
    console.log("PASS A1 diagnostics in two isolated browser contexts");
    assert.deepEqual(errors, [], "Unhandled browser errors");
    console.log("PASS browser suite using " + browser.version());
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
