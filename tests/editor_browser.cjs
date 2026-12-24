// Real browser, real Flask app entry points, synthetic portal. Starts and stops only its own servers.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const readline = require("node:readline");
const {spawn} = require("node:child_process");
const {chromium} = require(process.env.CROCODILE_PLAYWRIGHT_PATH ||
  path.resolve(__dirname, "../output/playwright/runner/node_modules/playwright"));

async function fixture(database) {
  const proc = spawn(process.env.CROCODILE_PYTHON || "python",
    ["-B", "-u", path.join(__dirname, "serve_editor_fixture.py"), database],
    {stdio: ["pipe", "pipe", "pipe"], windowsHide: true});
  proc.stderr.on("data", chunk => process.stderr.write(chunk));
  const finished = new Promise((ok, fail) => {
    proc.once("error", fail);
    proc.once("close", code => code === 0 ? ok() : fail(Error("fixture exit " + code)));
  });
  const reader = readline.createInterface({input: proc.stdout});
  let timer;
  try {
    const urls = await Promise.race([
      new Promise((ok, fail) => reader.once("line", line => {
        try { ok(JSON.parse(line)); } catch (e) { fail(e); }
      })),
      finished.then(() => { throw Error("fixture exited before startup"); }),
      new Promise((_, fail) => {timer = setTimeout(() => fail(Error("fixture startup timeout")), 20000);}),
    ]);
    return {...urls, stop: () => { proc.stdin.end("\n"); return finished; }};
  } catch (err) {
    proc.stdin.end("\n"); throw err;
  } finally {clearTimeout(timer); reader.close();}
}

(async () => {
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), "croc-b5-browser-"));
  const db = path.join(temp, "fixture.sqlite3");
  const browser = await chromium.launch(process.env.CROCODILE_CHROMIUM_PATH
    ? {executablePath: process.env.CROCODILE_CHROMIUM_PATH} : {});
  const errors = [];
  let live;
  try {
    live = await fixture(db);
    const context = await browser.newContext({viewport:{width:390,height:844}, hasTouch:true});
    const p = await context.newPage();
    p.on("pageerror", e => errors.push(e.message));
    for (const [sid, status] of [["guest",403],["player",403],["down",503]]) {
      assert.equal((await p.goto(live.editor + "/start?sessionId=" + sid)).status(), status);
      assert.equal(await p.locator("form").count(), 0);
      assert.equal((await p.request.get(live.editor + "/missions.json")).status(), 403);
    }
    await p.goto(live.editor + "/start?sessionId=teacher");
    assert.equal(new URL(p.url()).search, "");
    const catalog = async () => (await p.request.get(live.editor + "/missions.json")).json();
    const before = await catalog();
    assert.equal(before.length, 20);

    const players = [];
    for (const name of ["Хост", "Участник 2", "Участник 3"]) {
      const c = await browser.newContext(); const pg = await c.newPage();
      pg.on("pageerror", e => errors.push(e.message));
      await pg.goto(live.game); await pg.locator("#player-name").fill(name); players.push(pg);
    }
    const host = players[0]; await host.locator("#open-create").click();
    await host.locator("#topics label").filter({hasText:"Проверка редактора"}).click();
    await host.locator("#create-submit").click(); await host.locator("#lobby-code").waitFor({state:"visible"});
    const code = (await host.locator("#lobby-code").innerText()).trim(); assert.match(code, /^[A-Z]{4}$/);
    for (const pg of players.slice(1)) {
      await pg.locator("#open-join").click(); await pg.locator("#room-code-input").fill(code);
      await pg.locator("#join-submit").click(); await pg.locator("#screen-lobby").waitFor();
    }
    await p.locator("[name=topic]").selectOption("test_class");
    await p.locator("[name=title]").fill("Учебный пример № 1");
    await p.locator("[name=word]").fill("фӕндыр");
    await p.locator("[name=translation]").fill("фандыр");
    await p.locator("[name=description]").fill("Музыкальный инструмент");
    await p.getByRole("button", {name:"Добавить миссию"}).click(); await p.getByRole("status").waitFor();
    const saved = await catalog();
    assert.deepEqual(saved.slice(0,20), before); assert.equal(saved.length,21);
    assert.deepEqual(Object.keys(saved[20]).sort(), ["idMission","NameMission","DescriptionMission"].sort());
    assert.equal(saved[20].NameMission,"Учебный пример № 1");
    const downloading = p.waitForEvent("download");
    await p.getByRole("link",{name:"Скачать missions.json"}).click(); const downloaded = await downloading;
    assert.equal(downloaded.suggestedFilename(), "missions.json");
    assert.deepEqual(JSON.parse(fs.readFileSync(await downloaded.path(), "utf8")), saved);
    if (process.env.CROCODILE_EDITOR_SHOT) await p.screenshot({path:process.env.CROCODILE_EDITOR_SHOT, fullPage:true});

    await host.locator("#start-game").click();
    const choice = host.locator("#word-options button");
    await choice.first().waitFor(); assert.equal(await choice.count(),1);
    assert.equal((await choice.innerText()).trim(),"фӕндыр"); await choice.click();
    await players[1].locator("#guess-input").fill("фӕндыр"); await players[1].locator("#guess-input").press("Enter");
    await players[1].waitForFunction(()=>document.querySelector("#guess-feedback").textContent.includes("Верно!"));
    for (const pg of players) await pg.context().close();

    await live.stop(); live = null; live = await fixture(db);
    await p.goto(live.editor + "/start?sessionId=teacher");
    assert.deepEqual(await catalog(), saved);
    assert.deepEqual(errors, []);
    console.log("PASS B5: guest 403, player 403, API down 503; teacher created and downloaded 21 catalog rows; 20 old IDs unchanged; new mission selected and guessed in real 3-player match in an already running game; both apps restarted: exact catalog retained; no page errors");
  } finally {
    await browser.close(); if (live) await live.stop();
    for (const suffix of ["","-wal","-shm","-journal"]) fs.rmSync(db+suffix, {force:true});
    fs.rmdirSync(temp);
  }
})().catch(err => {console.error(err); process.exitCode = 1;});
