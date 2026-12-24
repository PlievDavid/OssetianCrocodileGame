const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const PLAYWRIGHT = process.env.CROCODILE_PLAYWRIGHT_PATH || path.resolve(
  __dirname, "../output/playwright/runner/node_modules/playwright"
);
const { chromium } = require(PLAYWRIGHT);
const base = process.argv[2] || "http://127.0.0.1:5000";
const output = path.resolve(__dirname, "../output/playwright/screenshots");
const sizes = [[320, 568], [360, 640], [375, 812], [390, 844], [568, 320], [667, 375],
  [844, 390], [761, 497], [800, 500], [960, 520], [768, 1024], [1280, 720], [1440, 900], [1920, 1080]];

async function fits(page, view) {
  const actions = {
    home: ["#player-name", "#open-create", "#open-join", "#open-rules"],
    create: ["#screen-create [data-back]", "#create-submit"],
    join: ["#screen-join [data-back]", "#room-code-input", "#join-submit"],
    lobby: ["#copy-code", "#start-game", "#leave-room"],
  };
  const actual = await page.evaluate(selectors => {
    const root = document.documentElement;
    const clipped = selectors.filter(s => {
      const node = document.querySelector(s);
      if (node.hidden) return false;
      const box = node.getBoundingClientRect();
      const atCenter = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
      return box.top < 0 || box.bottom > innerHeight + 1 || !node.contains(atCenter);
    });
    return {width:root.scrollWidth, height:root.scrollHeight, w:innerWidth, h:innerHeight, clipped};
  }, actions[view]);
  assert.ok(actual.width <= actual.w + 1 && actual.height <= actual.h + 1 && !actual.clipped.length,
    view + " at " + JSON.stringify(actual));
}

async function screen(page, view, shot = null) {
  const section = page.locator("#screen-" + view);
  await section.waitFor({ state: "visible" });
  assert.ok(await page.evaluate(() =>
    document.documentElement.scrollWidth <= document.documentElement.clientWidth
  ), "Horizontal overflow on " + view + " at " + page.viewportSize().width);
  if (shot) {
    await fits(page, view);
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

// A row can have the right coordinates yet be covered by the actions panel.
// Use the real hit target, then wheel and keyboard input against a populated list.
async function usableRoster(page) {
  const roster = page.locator("#player-list");
  await roster.focus();
  // Cancel any native scrolling left by a previous viewport before testing wheel input.
  await roster.evaluate(el => el.scrollTo({top:0, behavior:"instant"}));
  async function rowPoint(row) {
    const point = await row.evaluate(el => {
      const row = el.getBoundingClientRect(), list = el.parentElement.getBoundingClientRect();
      const top = Math.max(row.top, list.top, 0), bottom = Math.min(row.bottom, list.bottom, innerHeight);
      const x = row.left + row.width / 2, y = (top + bottom) / 2;
      return top < bottom && el.contains(document.elementFromPoint(x, y)) ? {x, y} : null;
    });
    assert.ok(point, `Roster row is covered at ${JSON.stringify(page.viewportSize())}: ${await row.innerText()}`);
    return point;
  }
  const first = await rowPoint(roster.locator("li").first());
  await page.mouse.move(first.x, first.y);
  await page.mouse.wheel(0, 24);
  await page.waitForFunction(() => document.getElementById("player-list").scrollTop > 0);
  await page.keyboard.press("End");
  await page.waitForFunction(() => {
    const el = document.getElementById("player-list");
    return el.scrollTop + el.clientHeight >= el.scrollHeight - 1;
  });
  await rowPoint(roster.locator("li").last());
}

async function main() {
  fs.mkdirSync(output, { recursive: true });
  const browserPath = process.env.CROCODILE_CHROMIUM_PATH || process.env.CROCODILE_CHROMIUM_EXECUTABLE;
  const browser = await chromium.launch({
    ...(browserPath
      ? { executablePath: browserPath }
      : { channel: process.env.CROCODILE_CHROMIUM_CHANNEL || "msedge" }),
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

    // A single-player screenshot cannot reveal the actions being pushed below the fold.
    const fullHost = await context(360, 640, true);
    const full = fullHost.page, fullCode = await create(full, "Алан");
    const members = [];
    for (const n of ["Давид", "Мадина", "Сослан", "Зарина", "А".repeat(32), "Аслан", "Диана"]) {
      const member = await context(360, 640, true);
      members.push(member);
      await join(member.page, n, fullCode);
    }
    await count(full, 8);
    for (const [w,h] of sizes) {
      await full.setViewportSize({width:w,height:h});
      await fits(full, "lobby");
    }
    // Include both sides of the short landscape/desktop layout switch, plus narrow portrait.
    for (const [width, height] of [[800, 500], [761, 497], [960, 520], [800, 533],
      [960, 540], [800, 496], [360, 500]]) {
      await full.setViewportSize({width, height});
      await usableRoster(full);
      await fits(full, "lobby");
    }
    console.log("PASS short full lobbies: visible first/last rows, wheel, keyboard and actions");
    await full.setViewportSize({width:360,height:640});
    await full.locator("#copy-code").click();
    await full.locator("#copy-status").getByText("Код скопирован.").waitFor();
    await fits(full, "lobby");
    const roster = full.locator("#player-list");
    assert.ok(await roster.evaluate(n => n.scrollHeight > n.clientHeight));
    await roster.focus();
    await full.keyboard.press("End");
    await full.waitForFunction(() => {
      const list = document.querySelector("#player-list");
      return list.lastElementChild.getBoundingClientRect().bottom <= list.getBoundingClientRect().bottom + 1;
    });
    assert.equal(await full.evaluate(() => scrollY), 0);
    await fits(members[0].page, "lobby"); // guest has no start button
    // At extreme heights (software keyboard or zoom) flow must remain scrollable, not clipped.
    await full.setViewportSize({width:320,height:280});
    await full.locator("#leave-room").click();
    await screen(full, "home");
    await count(members[0].page, 7);
    await members[0].page.locator("#start-game").waitFor({state:"visible"});
    await fullHost.ctx.close();
    for (const m of members) await m.ctx.close();
    console.log("PASS full lobby on " + sizes.length + " viewports, keyboard roster, copy feedback and host hand-off");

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
