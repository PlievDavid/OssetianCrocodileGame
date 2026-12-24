/* Standalone real-browser regression for the component. Install playwright locally
   (or set NODE_PATH); set BROWSER_CHANNEL=msedge to use installed Microsoft Edge. */
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path");
const { chromium } = require(process.env.CROCODILE_PLAYWRIGHT_PATH || "playwright");
const root = path.resolve(__dirname,".."), read = file => fs.readFileSync(path.join(root,file),"utf8");
const html=read("templates/game/components/canvas.html"), css=read("static/game/canvas/canvas.css"), js=read("static/game/canvas/canvas.js");
const tests=[];
async function setup(page) {
  await page.setContent('<meta name="viewport" content="width=device-width,initial-scale=1"><main style="padding:3px;max-width:920px">'+html+'</main>');
  await page.addStyleTag({content:css}); await page.addScriptTag({content:js});
  await page.evaluate(()=>{
    // Fix one raster backend for the repeated readbacks used by exact replay comparisons.
    document.querySelector("canvas").getContext("2d",{alpha:false,willReadFrequently:true});
    window.sent=[]; window.clears=0;
    window.widget=window.CrocCanvas.create({root:document.querySelector("[data-croc-canvas]"),onStroke:s=>sent.push(s),onClear:()=>clears++});
    widget.setRound("r1"); widget.setDrawingEnabled(true);
    const el=document.querySelector("canvas");
    window.pixel=(x,y)=>Array.from(el.getContext("2d").getImageData(Math.round(x*(el.width-1)),Math.round(y*(el.height-1)),1,1).data);
    window.hash=()=>el.toDataURL();
  });
}
(async()=>{
  const browser=await chromium.launch({headless:true,...(process.env.BROWSER_CHANNEL?{channel:process.env.BROWSER_CHANNEL}:{})});
  try {
    const ctx=await browser.newContext({viewport:{width:1366,height:768},deviceScaleFactor:1});
    const page=await ctx.newPage(), failures=[]; page.on("pageerror",e=>failures.push(e.message));
    await setup(page);
    const paper=page.locator("[data-paper]"), getBox=()=>paper.boundingBox();
    const pos=(b,x,y)=>[b.x+b.width*x,b.y+b.height*y];
    let b=await getBox();
    assert.equal(await page.locator("[data-color]").count(),12); assert.equal(await page.locator("[data-width]").count(),5);
    await page.mouse.click(...pos(b,.2,.2)); assert.deepEqual(await page.evaluate(()=>pixel(.2,.2)),[0,0,0,255]);
    assert.equal(await page.evaluate(()=>sent[0].points.length),1);
    await page.locator('[data-color="#D63843"]').click(); await page.locator('[data-width="0.04"]').click();
    await paper.scrollIntoViewIfNeeded(); b=await getBox();
    await page.mouse.move(...pos(b,.1,.45)); await page.mouse.down();
    for (let i=1;i<=6;i++) {
      await page.mouse.move(...pos(b,.1+i*.12,.45),{steps:4});
      await page.waitForTimeout(50);
    }
    await page.mouse.up();
    const packets=await page.evaluate(()=>sent.filter(s=>s.color==="#D63843"));
    assert.ok(packets.length>=4);
    for (const [i,s] of packets.entries()) {
      assert.equal(s.sequence,i); assert.equal(s.strokeId,packets[0].strokeId);
      assert.ok(s.points.length>0 && s.points.length<=32); assert.equal(s.width,.04);
      assert.ok(!("roundId" in s) && s.points.every(p=>p.x>=0 && p.x<=1 && p.y>=0 && p.y<=1));
      if (i) assert.deepEqual(s.points[0],packets[i-1].points.at(-1));
    }
    assert.ok(await page.evaluate(()=>Array.from({length:65},(_,i)=>pixel(.11+i*.01,.45)).every(([r,g,b])=>Math.abs(r-214)<=1 && Math.abs(g-56)<=1 && Math.abs(b-67)<=1)));
    await page.locator('[data-tool="eraser"]').click(); await paper.scrollIntoViewIfNeeded(); b=await getBox();
    await page.mouse.click(...pos(b,.46,.45)); assert.deepEqual(await page.evaluate(()=>pixel(.46,.45)),[255,255,255,255]);
    assert.equal(await page.evaluate(()=>sent.at(-1).tool),"eraser");
    tests.push("mouse/dot/brush sizes/palette/continuous batched path/eraser");
    const before=await page.evaluate(()=>({img:hash(),n:sent.length,data:structuredClone(sent)}));
    await page.evaluate(()=>{widget.clear(); for(const s of sent) widget.applyStroke(s);});
    assert.ok(await page.evaluate(()=>hash())===before.img,"replay/role raster mismatch");
    await page.evaluate(()=>widget.restoreDrawing(sent)); assert.ok(await page.evaluate(()=>hash())===before.img,"replay/role raster mismatch");
    assert.equal(await page.evaluate(()=>sent.length),before.n);
    await page.locator("[data-clear]").click(); await page.locator("[data-cancel]").click();
    assert.ok(await page.evaluate(()=>hash())===before.img,"replay/role raster mismatch"); assert.equal(await page.evaluate(()=>clears),0);
    await page.locator("[data-clear]").click(); await page.keyboard.press("Escape"); assert.ok(await page.locator("[data-confirm-box]").isHidden());
    await page.locator("[data-clear]").click(); await page.locator("[data-confirm]").click();
    assert.equal(await page.evaluate(()=>clears),1); assert.deepEqual(await page.evaluate(()=>pixel(.2,.2)),[255,255,255,255]);
    await page.evaluate(()=>{widget.restoreDrawing(sent);widget.setDrawingEnabled(false);widget.setRound("r1")});
    assert.ok(await page.locator("[data-tools]").isHidden());assert.equal(await page.evaluate(()=>getComputedStyle(document.querySelector("canvas")).touchAction),"auto");
    await paper.scrollIntoViewIfNeeded(); b=await getBox(); await page.mouse.click(...pos(b,.8,.8));
    assert.ok(await page.evaluate(()=>hash())===before.img,"replay/role raster mismatch"); assert.equal(await page.evaluate(()=>sent.length),before.n);
    tests.push("network replay/restoration pixel-identical without echoes; confirmation/cancel/Esc/role lock");
    for(const [w,h] of [[320,568],[360,640],[568,320],[768,1024],[1280,720],[375,812],[390,844],[1366,768],[1920,1080],[812,375]]) {
      await page.setViewportSize({width:w,height:h}); await page.evaluate(()=>widget.resize()); b=await getBox();
      assert.ok(Math.abs(b.height*4/3-b.width)<1); assert.deepEqual(await page.evaluate(()=>pixel(.2,.2)),[0,0,0,255]);
      assert.ok(await page.evaluate(()=>pixel(.65,.45).every((v,i)=>Math.abs(v-[214,56,67,255][i])<=1)));
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
    }
    await page.evaluate(()=>widget.setRound("r2")); assert.deepEqual(await page.evaluate(()=>pixel(.2,.2)),[255,255,255,255]);
    // Server permits 64 points in a validated incoming packet, even though
    // this component sends client packets of at most 32 points.
    await page.evaluate(()=>widget.restoreDrawing([{strokeId:"server64",sequence:0,tool:"brush",color:"#000000",width:.04,points:Array.from({length:64},(_,i)=>({x:.1+i*.012,y:.5}))}]));
    assert.equal((await page.evaluate(()=>pixel(.8,.5)))[0],0);
    await page.evaluate(()=>widget.setRound("r3")); assert.deepEqual(await page.evaluate(()=>pixel(.8,.5)),[255,255,255,255]);
    tests.push("normalized placement after 5 target viewports and landscape rotation; same/new-round behavior");
    const mobile=await browser.newContext({viewport:{width:390,height:844},isMobile:true,deviceScaleFactor:3,hasTouch:true});
    const phone=await mobile.newPage();phone.on("pageerror",e=>failures.push(e.message)); await setup(phone);
    const mb=await phone.locator("canvas").boundingBox(); const cdp=await mobile.newCDPSession(phone);
    const contact=(x,y)=>({x:mb.x+mb.width*x,y:mb.y+mb.height*y});
    assert.equal(await phone.evaluate(()=>getComputedStyle(document.querySelector("canvas")).touchAction),"none");
    assert.equal(await phone.evaluate(()=>document.querySelector("canvas").width),Math.round(mb.width*3));
    await cdp.send("Input.dispatchTouchEvent",{type:"touchStart",touchPoints:[contact(.1,.2)]});
    await cdp.send("Input.dispatchTouchEvent",{type:"touchMove",touchPoints:[contact(.4,.4)]});
    await cdp.send("Input.dispatchTouchEvent",{type:"touchEnd",touchPoints:[]});
    assert.ok(await phone.evaluate(()=>sent.length>=1 && pixel(.4,.4)[0]<20 && window.scrollY===0));
    await cdp.send("Input.dispatchMouseEvent",{type:"mousePressed",button:"left",buttons:1,clickCount:1,pointerType:"pen",...contact(.35,.55)});
    await cdp.send("Input.dispatchMouseEvent",{type:"mouseReleased",button:"left",buttons:0,clickCount:1,pointerType:"pen",...contact(.35,.55)});
    assert.ok(await phone.evaluate(()=>pixel(.35,.55)[0]<20));
    const n=await phone.evaluate(()=>sent.length);
    await cdp.send("Input.dispatchTouchEvent",{type:"touchStart",touchPoints:[contact(.55,.6)]});
    await cdp.send("Input.dispatchTouchEvent",{type:"touchCancel",touchPoints:[]});
    assert.ok(await phone.evaluate(()=>sent.length)>n);
    // Prevent pending animation from drawing after role loss or an authoritative round change.
    await cdp.send("Input.dispatchTouchEvent",{type:"touchStart",touchPoints:[contact(.6,.7)]});
    await phone.evaluate(()=>{widget.setDrawingEnabled(false);widget.setRound("next");});
    const stopped=await phone.evaluate(()=>sent.length);
    await cdp.send("Input.dispatchTouchEvent",{type:"touchEnd",touchPoints:[]});
    await phone.waitForTimeout(70);
    assert.equal(await phone.evaluate(()=>sent.length),stopped);assert.deepEqual(await phone.evaluate(()=>pixel(.6,.7)),[255,255,255,255]);
    tests.push("emulated touch, cancel, pass-through as viewer, pen and DPR 3; no late emissions");
    await page.evaluate(()=>widget.destroy()); await phone.evaluate(()=>widget.destroy());
    assert.deepEqual(failures,[]); console.log("PASS "+tests.join("; "));
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
