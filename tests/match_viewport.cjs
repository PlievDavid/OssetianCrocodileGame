const assert = require("node:assert/strict");

// Test actual round and result screens after Socket.IO drives their state.
// Deliberate internal list scrolling is allowed, but the page, timer and
// persistent actions must not move away or be hidden under another control.
const viewports = [[320,568], [360,640], [568,320], [800,500], [768,1024], [1280,720]];
async function fitsMatch(page, selectors, phase) {
  const original = page.viewportSize();
  try {
    for (const [width, height] of viewports) {
      await page.setViewportSize({width,height});
      const result = await page.evaluate(keys => {
        const d=document.documentElement;
        const covered=keys.filter(key=>{
          const el=document.querySelector(key);
          if (!el) return true;
          const r=el.getBoundingClientRect();
          return !r.width || !r.height || r.top < -1 || r.bottom > innerHeight + 1
            || !el.contains(document.elementFromPoint(r.x+r.width/2, r.y+r.height/2));
        });
        return {width:d.scrollWidth,height:d.scrollHeight,covered};
      }, selectors);
      assert.ok(result.width <= width+1 && result.height <= height+1 && !result.covered.length,
        phase + " at " + width + "x" + height + ": " + JSON.stringify(result));
    }
    console.log("PASS viewport: " + phase + ", " + viewports.length + " sizes, primary hit targets and document extent");
  } finally { await page.setViewportSize(original); }
}
module.exports = fitsMatch;
