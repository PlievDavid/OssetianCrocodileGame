const assert = require("node:assert/strict");
const fitsMatch = require("./match_viewport.cjs");

// Called by browser_smoke.cjs with the same Playwright contexts as the lobby suite.
module.exports = async function matchChecks({context, create, join, ready}) {
  const members = [];
  try {
    for (const [width, height, skew] of [
      [1280, 800, 0], [768, 1024, 0], [390, 844, 120000], [980, 850, -86400000],
    ]) {
      members.push(await context(width, height, width < 800, skew));
    }
    const [host, leaving, second, third] = members.map(({page}) => page);
    const code = await create(host, "Алан");
    for (const [p, n] of [[leaving, "Батрадз"], [second, "Сослан"], [third, "Давид"]]) {
      await join(p, n, code);
    }

    async function choose(artist) {
      const first = artist.locator("#word-options .word-option").first();
      const word = await first.textContent(); await first.click(); return word;
    }
    async function guess(page, word) {
      const input = page.locator("#guess-input");
      await ready(page, "#guess-input");
      await input.fill(word); await input.press("Enter");
    }
    await host.locator("#start-game").click();
    await host.locator("#word-options .word-option").first().waitFor();
    await fitsMatch(host, ["#timer","#word-options > .word-option:first-child, #word-options > .artist-option-card:first-child .word-option","#word-options > .word-option:last-child, #word-options > .artist-option-card:last-child .word-option","#leave-game"], "choice");
    const word = await choose(host);
    for (const p of [leaving, second, third]) await ready(p, "#guess-input");
    // Each tab receives the phase change separately; reading before the artist's event races its previous 15s clock.
    await Promise.all([host, second, third].map(p => p.waitForFunction(() =>
      document.getElementById("timer-label").textContent === "на ответ")));
    const counts = await Promise.all([host, second, third].map(async (p) =>
      Number(await p.locator("#timer-value").textContent())));
    assert.ok(counts.every((t) => t > 80 && t <= 90), "90s phase on skewed clocks: " + counts);
    assert.ok(Math.max(...counts) - Math.min(...counts) <= 1, "same phase time: " + counts);

    await fitsMatch(second, ["#timer","#guess-input","#guess-submit","#leave-game"], "guess");
    await guess(second, "неверно");
    await second.waitForFunction(() => document.getElementById("guess-feedback").textContent.includes("Неверно"));
    assert.equal(await second.evaluate(() => document.activeElement.id), "guess-input");
    await second.keyboard.insertText(word);
    assert.equal(await second.locator("#guess-input").inputValue(), word);
    await ready(second, "#guess-submit");
    await second.keyboard.press("Enter");
    await second.waitForFunction(() => document.getElementById("guess-feedback").textContent.includes("Верно!"));
    await guess(third, word);
    await third.waitForFunction(() => document.getElementById("guess-feedback").textContent.includes("Верно!"));
    await leaving.locator("#leave-game").click();
    await leaving.locator("#screen-home").waitFor({state: "visible"});
    for (const [artist, guessers] of [[second, [host, third]], [third, [host, second]]]) {
      const next = await choose(artist);
      for (const p of guessers) await guess(p, next);
    }

    for (const p of [host, second, third]) {
      await p.locator("#screen-results").waitFor({state: "visible"});
      assert.deepEqual(await p.locator("#results-list .score-value").allTextContents(), ["4", "4", "4"]);
    }
    await fitsMatch(host, ["#rematch","#leave-results"], "results");
    await host.locator("#rematch").click();
    for (const p of [host, second, third]) {
      await p.locator("#screen-game").waitFor({state: "visible"});
      await p.waitForFunction(() => {
        const cells = [...document.querySelectorAll("#score-list .score-value")];
        return cells.length === 3 && cells.every(el => el.textContent === "0");
      });
    }
    console.log("PASS match: skewed clocks, keyboard retry, 4→3 departure, scoring and rematch");
  } finally {
    await Promise.all(members.map(({ctx}) => ctx.close()));
  }
};
