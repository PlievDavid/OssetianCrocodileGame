// Start the game locally on loopback with a temporary/in-memory DB.
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const { chromium }=require(process.env.CROCODILE_PLAYWRIGHT_PATH ||
  path.resolve(__dirname,"../output/playwright/runner/node_modules/playwright"));
const base=process.argv[2] || "http://127.0.0.1:53493";
const origin=new URL(base);
if(origin.hostname!=="127.0.0.1") throw Error("local synthetic data only");
const seeds=JSON.parse(fs.readFileSync(path.resolve(__dirname,"../missions/seed.json"),"utf8"));
const translations=new Map(seeds.missions.map(m=>[m.word,m.translation_ru.trim()]));
const out=process.env.CROCODILE_TRANSLATION_SHOTS;
if(out)fs.mkdirSync(out,{recursive:true});
(async()=>{
  const browser=await chromium.launch(process.env.CROCODILE_CHROMIUM_PATH?
    {executablePath:process.env.CROCODILE_CHROMIUM_PATH}:{});
  const pages=[], traces=[], errors=[];
  try {
    for(const [index,name,width,height,touch] of [
      [0,"Artist",1280,800,false],[1,"Reader",390,844,true],[2,"Viewer",1024,768,false]
    ]){
      const ctx=await browser.newContext({viewport:{width,height},hasTouch:touch,isMobile:touch,deviceScaleFactor:1});
      const p=await ctx.newPage();pages.push(p);traces.push([]);
      p.setDefaultTimeout(7500);
      p.on("pageerror",e=>errors.push(String(e)));
      p.on("websocket",ws=>ws.on("framereceived",frame=>{
        if(ws.url().includes("/socket.io/")) traces[index].push(String(frame.payload));
      }));
      p.on("response",response=>{
        if(response.url().includes("/socket.io/") && response.request().method()==="GET"){
          response.text().then(text=>traces[index].push(text)).catch(()=>{});
        }
      });
      await p.goto(base);
      await p.locator("#player-name").fill(name);
    }
    const [host,mobile,viewer]=pages;
    const options=p=>p.locator("#word-options .word-option");
    const translation=p=>p.locator("#word-options .artist-option-card");
    async function remainSelection(p,count){
      assert.equal(await options(p).count(),count);
      assert(await p.locator("#choice-panel").isVisible(),"still choosing, no accidental word commit");
      assert(await p.locator("#word-current").isHidden());
      assert(await p.locator("#artist-word").innerText()==="");
    }
    async function inspect(p,index){
      const card=translation(p).nth(index);
      const word=(await card.locator(".word-option").innerText()).trim();
      await card.locator("details[open] .artist-translation-text").waitFor({state:"visible"});
      assert.equal((await card.locator(".artist-translation-text").innerText()).trim(),translations.get(word));
      assert.equal(await p.locator("#word-options details[open]").count(),1);
      return word;
    }
    async function noOptions(p){
      assert(await p.locator("#choice-panel").isHidden());
      assert.equal(await options(p).count(),0);
      assert.equal(await translation(p).count(),0);
    }
    async function guess(p,word){
      await p.locator("#guess-input").fill(word);await p.locator("#guess-input").press("Enter");
    }
    await host.locator("#open-create").click();
    await host.locator("#create-submit").click();
    await host.locator("#lobby-code").waitFor();const code=await host.locator("#lobby-code").innerText();
    for(const p of [mobile,viewer]){
      await p.locator("#open-join").click();
      await p.locator("#room-code-input").fill(code);
      await p.locator("#join-submit").click();
      await p.locator("#lobby-code").waitFor();
    }
    await host.locator("#start-game").click();await options(host).first().waitFor();
    const offered=await options(host).allTextContents();
    assert.equal(offered.length,3);
    await noOptions(mobile);await noOptions(viewer);

    // Desktop hover reveals the source translation. Real keyboard focus can
    // inspect a different word without pressing the main choice.
    await options(host).nth(0).hover(); await inspect(host,0);
    await remainSelection(host,3);
    await options(host).nth(0).focus();
    await host.keyboard.press("Tab");
    await host.keyboard.press("Tab");
    assert(await options(host).nth(1).evaluate(el=>document.activeElement===el));
    await inspect(host,1); await remainSelection(host,3);
    if(out)await host.screenshot({path:path.join(out,"hover-keyboard.png")});

    // Reload active artist via sessionStorage resume. Nothing chosen yet.
    await host.reload();await options(host).first().waitFor();
    assert.deepEqual(await options(host).allTextContents(),offered);
    await options(host).nth(0).hover();
    const first=await inspect(host,0);await remainSelection(host,3);
    if(out)await host.screenshot({path:path.join(out,"artist-reload.png")});
    // The main option's Enter still chooses intentionally.
    await options(host).nth(0).focus();
    await host.keyboard.press("Enter");
    await host.locator("#artist-word").waitFor({state:"visible"});
    assert.equal(await host.locator("#artist-word").innerText(),first);
    await noOptions(mobile);await noOptions(viewer);
    await guess(mobile,first); await guess(viewer,first);

    // New artist on a touch device sees translations only after their own role
    // begins. Tap the native disclosure, never the main option by accident.
    await options(mobile).first().waitFor();
    await translation(mobile).nth(0).locator("summary").tap();
    const second=await inspect(mobile,0);await remainSelection(mobile,3);
    await translation(mobile).nth(1).locator("summary").tap();
    await inspect(mobile,1);await remainSelection(mobile,3);
    if(out)await mobile.screenshot({path:path.join(out,"mobile-touch.png")});
    assert.equal(await host.locator("#word-options .artist-option-card").count(),0);
    await noOptions(viewer);
    // Viewer was never artist, verify actual incoming live Socket.IO frames:
    // no translations, no options; host and mobile each received translations.
    await viewer.waitForTimeout(100);
    assert(traces[0].some(t=>t.includes('"translationRu"')),"host wire trace");
    assert(traces[1].some(t=>t.includes('"translationRu"')),"second artist wire trace");
    assert(traces[2].length>0,"observer received actual transport traffic");
    assert(!traces[2].some(t=>t.includes('"translationRu"') || t.includes('"word_options"')),"observer privacy");
    // Losing the third member while choosing aborts the round to the lobby.
    // The former artist must not retain even hidden translation DOM.
    await viewer.locator("#leave-game").click();
    await mobile.locator("#screen-lobby").waitFor();
    assert.equal(await translation(mobile).count(),0);
    assert.equal(await mobile.locator("#artist-word").textContent(),"");
    assert.deepEqual(errors,[]);
    const stats={browser:browser.version(),desktopOptions:offered.length,actualTranslations:offered.map(w=>translations.get(w)),
      secondTranslation:translations.get(second),viewerPackets:traces[2].length,
      visitorReceivedTranslations:false,realHover:true,realKeyboardFocus:true,
      realTouch:true,artistReload:true,selectionOnTranslation:false,abortClearedPrivateDom:true,pageErrors:errors};
    if(out)fs.writeFileSync(path.join(out,"browser.json"),JSON.stringify(stats,null,2));
    console.log("PASS artist translations:",JSON.stringify(stats));
  } finally {await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
