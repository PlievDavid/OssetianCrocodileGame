// Run python tests/serve_drawing_browser_fixture.py --port 53461 first.
// Test actual browser pages with real Socket.IO, loopback-only fake portal.
"use strict";
const assert=require("node:assert/strict"), path=require("node:path"), fs=require("node:fs");
const { chromium }=require(process.env.CROCODILE_PLAYWRIGHT_PATH||path.resolve(__dirname,"../output/playwright/runner/node_modules/playwright"));
const base=process.argv[2]||"http://127.0.0.1:53461";
assert.equal(new URL(base).hostname,"127.0.0.1");
const paper="[data-paper]", tools="[data-tools]";
const key="rudz.game.crocodile.resume.v1";
const output=process.env.CROCODILE_DRAWING_SHOTS;
async function visible(p,selector){await p.locator(selector).waitFor({state:"visible"});}
const pause=ms=>new Promise(r=>setTimeout(r,ms));
async function pixel(p,x,y,drawn){
  await p.waitForFunction(([x,y,drawn])=>{
    const c=document.querySelector("[data-paper]"), w=c?.width,h=c?.height;
    if(!w||!h||!c.getBoundingClientRect().width)return false;
    const rgba=c.getContext("2d").getImageData(Math.round(x*(w-1)),Math.round(y*(h-1)),1,1).data;
    return (rgba[3]>200&&Math.min(...rgba.slice(0,3))<200)===drawn;
  },[x,y,drawn]);
}
async function line(p,touch,x1,y1,x2,y2){
  const c=p.locator(paper);await c.scrollIntoViewIfNeeded();
  const b=await c.boundingBox();
  assert.ok(Math.abs(b.width-b.height*4/3)<1,"paper aspect");
  const points=Array.from({length:13},(_,i)=>({x:b.x+b.width*(x1+(x2-x1)*i/12),y:b.y+b.height*(y1+(y2-y1)*i/12)}));
  if(touch){
    const cdp=await p.context().newCDPSession(p);
    try{
      await cdp.send("Input.dispatchTouchEvent",{type:"touchStart",touchPoints:[points[0]]});
      for(const point of points.slice(1)) await cdp.send("Input.dispatchTouchEvent",{type:"touchMove",touchPoints:[point]});
      await cdp.send("Input.dispatchTouchEvent",{type:"touchEnd",touchPoints:[]});
    }finally{await cdp.detach()}
  }else{
    await p.mouse.move(points[0].x,points[0].y); await p.mouse.down();
    await p.mouse.move(points[12].x,points[12].y,{steps:12});await p.mouse.up();
  }
}
async function snapshot(p){
  return p.evaluate(k=>JSON.parse(sessionStorage.getItem(k)),key);
}
async function refresh(p){
  const before=await snapshot(p);assert.ok(before&&before.resumeToken);
  await p.reload();await visible(p,"#screen-game");
  assert.deepEqual(await snapshot(p),before);
  await p.waitForFunction(()=>document.querySelector("#connection").classList.contains("online"));
}
async function guess(p,word){
  await p.locator("#guess-input").fill(word);await p.locator("#guess-submit").click();
}
async function noSecret(p,word){
  assert.ok(!(await p.locator("#artist-word").innerText()).includes(word));
  assert.equal(await p.locator("#word-options button").count(),0);
  assert.ok(!(await p.evaluate(()=>JSON.stringify(Object.entries(sessionStorage)))).includes(word));
}
(async()=>{
  const browser=await chromium.launch(process.env.CROCODILE_CHROMIUM_PATH?{executablePath:process.env.CROCODILE_CHROMIUM_PATH}:{channel:"msedge"});
  const errors=[], pages=[], sizes=[[1280,720,false],[360,640,true],[568,320,false],[768,1024,false]], evidence=[];
  const snap=async(p,name)=>{if(output){fs.mkdirSync(output,{recursive:true});await p.screenshot({path:path.join(output,name+".png"),fullPage:true,animations:"disabled"})}};
  try{
    for(let i=0;i<4;i++){const [width,height,touch]=sizes[i], ctx=await browser.newContext({viewport:{width,height},deviceScaleFactor:touch?3:1,isMobile:touch,hasTouch:touch});
      const p=await ctx.newPage();p.setDefaultTimeout(20000);p.on("pageerror",e=>errors.push(e.message));pages.push(p);
      await p.goto(base+(i===1?"/start?sessionId=guest":"")); await p.locator("#player-name").fill("Тест "+(i+1));}
    const [host,guest,viewer]=pages;
    await host.locator("#open-create").click();await host.locator("#topics label").first().click();
    await host.locator("#create-submit").click();await visible(host,"#screen-lobby");
    const code=(await host.locator("#lobby-code").innerText()).trim();
    for(const p of pages.slice(1)){await p.locator("#open-join").click();await p.locator("#room-code-input").fill(code);await p.locator("#join-submit").click();await visible(p,"#screen-lobby");}
    assert.equal(new Set((await Promise.all(pages.map(snapshot))).map(r=>r.resumeToken)).size,4);
    await host.waitForFunction(()=>document.querySelectorAll("#player-list li").length===4);
    await host.locator("#start-game").click();
    let seen=new Set(), roundWords=[];
    for(let r=1;r<=4;r++){
      // Wait for this round's artist in the actual game UI.
      const artistIndex=await Promise.race(pages.map((p,i)=>p.waitForFunction(n=>document.querySelector("#round-number")?.textContent===String(n)&&!document.querySelector("#choice-panel").hidden,nGuard(r)).then(()=>i)));
      assert.ok(!seen.has(artistIndex));seen.add(artistIndex);
      const artist=pages[artistIndex], spectators=pages.filter(p=>p!==artist);
      await Promise.all(pages.map(p=>p.waitForFunction(n=>document.querySelector("#round-number").textContent===String(n),r)));
      let offered=await artist.locator("#word-options button").allTextContents();assert.ok(offered.length>0);
      if(r===1){
        await refresh(artist); await visible(artist,"#choice-panel");
        assert.deepEqual(await artist.locator("#word-options button").allTextContents(),offered);
      }
      const option=artist.locator("#word-options button").first(), word=(await option.innerText()).trim();roundWords.push(word);
      await option.click();await visible(artist,"#artist-word");await visible(artist,tools);
      for(const p of spectators){
        assert.ok(await p.locator(tools).isHidden());await noSecret(p,word);
        assert.equal(await p.locator("#request-hint,#hint-list,#hints-left,.hints-row,.hint-list").count(),0);
      }
      await Promise.all(pages.map(p=>pixel(p,.5,.5,false)));
      const touch=artistIndex===1;
      await line(artist,touch,.15,.25,.85,.25);
      await Promise.all(pages.map(p=>pixel(p,.5,.25,true)));
      if(r===1){
        // A viewer may gesture but cannot write.
        await line(viewer,false,.2,.6,.8,.6);
        await Promise.all(pages.map(p=>pixel(p,.5,.6,false)));
        // Restoring both artist and viewer must reproduce ink and role. The guessing UI
        // intentionally has no hint action, including after reload of a portal guest.
        await refresh(guest);await pixel(guest,.5,.25,true);await noSecret(guest,word);
        assert.equal(await guest.locator("#request-hint,#hint-list,#hints-left,.hints-row,.hint-list").count(),0);
        assert.equal(await pages[3].locator("#request-hint,#hint-list,#hints-left").count(),0);
        await refresh(artist);await pixel(artist,.5,.25,true);assert.equal((await artist.locator("#artist-word").textContent()).trim(),word);await visible(artist,tools);
        for(const [w,h] of [[320,568],[360,640],[568,320],[768,1024],[1280,720]]){
          await artist.setViewportSize({width:w,height:h});await pixel(artist,.5,.25,true);
          await snap(artist,"artist-"+w+"x"+h);
        }
        await artist.setViewportSize({width:1280,height:720});
        await artist.locator("[data-tool=eraser]").click();await line(artist,false,.5,.1,.5,.4);
        await Promise.all(pages.map(p=>pixel(p,.5,.25,false)));
        await artist.locator("[data-clear]").click();await artist.locator("[data-cancel]").click();
        await Promise.all(pages.map(p=>pixel(p,.3,.25,true)));
        await artist.locator("[data-clear]").click();await artist.locator("[data-confirm]").click();
        await Promise.all(pages.map(p=>pixel(p,.3,.25,false)));
        await artist.locator("[data-tool=brush]").click();await line(artist,false,.15,.25,.85,.25);
        await Promise.all(pages.map(p=>pixel(p,.5,.25,true)));
        await snap(artist,"restored-artist");await snap(guest,"restored-viewer");
        // Correct guess survives refresh (UI refuses to submit twice).
        await guess(guest,word);await guest.waitForFunction(()=>document.querySelector("#guess-feedback").textContent.includes("Верно!"));
        await refresh(guest);assert.ok(await guest.locator("#guess-input").isDisabled());
        assert.ok((await guest.locator("#guess-feedback").textContent()).includes("уже отгадал"));
        for(const p of spectators.filter(p=>p!==guest))await guess(p,word);
      }else{
        if(touch)await snap(artist,"touch-artist");
        for(const p of spectators)await guess(p,word);
      }
      evidence.push({round:r,artist:artistIndex,touch,word,inkReplicated:true});
    }
    for(const p of pages){await visible(p,"#screen-results");assert.deepEqual(await p.locator("#results-list .score-value").allTextContents(),["6","6","6","6"]);}
    await visible(guest,"#portal-login-form");
    await guest.locator("#portal-login").fill("guest_login");await guest.locator("#portal-password").fill("good");await guest.locator("#portal-login-submit").click();
    await guest.waitForFunction(()=>document.querySelector("#portal-result-status").textContent.includes("Результат сохранён на портале: 9"));
    const posts=await (await guest.request.get(base+"/__drawing_fixture/points")).json();
    assert.equal(posts.length,3);assert.deepEqual(posts.map(x=>x.body.points),[3,3,3]);assert.ok(posts.every(x=>x.path==="/api/sessions/guest/points"));
    await guest.reload();await guest.waitForFunction(()=>document.querySelector("#player-name").value==="Алан");
    assert.equal((await(await guest.request.get(base+"/__drawing_fixture/points")).json()).length,3);
    assert.deepEqual(errors,[]);console.log("PASS drawing/recovery/portal",JSON.stringify(evidence),"; four players, choosing/artist/viewer/guessed reload, mouse+CDP touch, no hint UI before/after reload, eraser/clear, four scores 6, guest 9 (3 per correct guess) without duplicate");
  }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1});
function nGuard(n){return n}
