// End-to-end drawing + Rudzyng API QA. Uses the exact official loopback fixture.
 // Required: CROCODILE_OFFICIAL_TEMPLATE path to untouched f05d3c4 checkout;
 // CROCODILE_PYTHON, CROCODILE_PLAYWRIGHT_PATH, CROCODILE_CHROMIUM_PATH.
 // node tests/drawing_portal_browser.cjs [output-directory]. Default ports 53450-53453, configurable with CROCODILE_DRAWING_PORT_BASE.
 // All accounts and data are public OFFICIAL TEST FIXTURES, never production.
const assert=require("node:assert/strict"), fs=require("node:fs"), path=require("node:path"), http=require("node:http");
const {spawn}=require("node:child_process");
const {chromium}=require(process.env.CROCODILE_PLAYWRIGHT_PATH);
const root=path.resolve(__dirname,".."), dir=path.resolve(process.argv[2]||path.join(root,"output","drawing-portal"));
fs.mkdirSync(dir,{recursive:true});
const label="drawing-portal";
const firstPort=Number(process.env.CROCODILE_DRAWING_PORT_BASE||53450);
assert.ok(Number.isInteger(firstPort)&&firstPort>=1024&&firstPort<=65532,"Choose four consecutive local test ports");
const ports={game:firstPort,portal:firstPort+1,proxy:firstPort+2,edit:firstPort+3};
const template=path.resolve(process.env.CROCODILE_OFFICIAL_TEMPLATE||"");
assert.ok(process.env.CROCODILE_OFFICIAL_TEMPLATE,"Set CROCODILE_OFFICIAL_TEMPLATE to the official test checkout");
const {execFileSync}=require("node:child_process");
assert.equal(execFileSync("git",["-c","safe.directory="+template,"-C",template,"rev-parse","HEAD"],{encoding:"utf8"}).trim(),"f05d3c4658dc2608979da8d341137368c2c6cb3f");
const base=key=>"http://127.0.0.1:"+ports[key];
const gamePath=root;
const db=path.join(dir,"fixture-"+label+"-"+Date.now()+".sqlite3");
const python=process.env.CROCODILE_PYTHON||"python";
const trace=[], stages=[], children=[], pageerrors=[], leaks=[];
// Consume HTTP bodies explicitly. Also avoids the Node 24 undici parser glitch during startup.
function fetch(url) {return new Promise((ok,fail)=>{http.get(url,{agent:false},res=>{let chunks=[];res.on("data",c=>chunks.push(c));res.on("end",()=>{const body=Buffer.concat(chunks).toString();ok({status:res.statusCode,json:async()=>JSON.parse(body)})});res.on("error",fail)}).on("error",fail)})}
const records=()=>fetch(base("portal")+"/api/results").then(r=>r.json());
const pause=ms=>new Promise(r=>setTimeout(r,ms));
async function eventually(fn,ms=12000){const t=Date.now(); let err; do {try {const result=await fn();if(result)return result;}catch(e){err=e;}await pause(100);} while(Date.now()-t<ms);throw err||Error("condition timeout");}
function server(tag,cwd,args,env) {
 const file=fs.openSync(path.join(dir,label+"-"+tag+".log"),"w");
 const proc=spawn(python,["-B","-u",...args],{cwd,env:{...process.env,PYTHONIOENCODING:"utf-8",...env},stdio:["ignore",file,file],windowsHide:true});
 fs.closeSync(file);const ended=new Promise(resolve=>proc.once("close",resolve));children.push([proc,ended]);return proc;
}
async function ready(url){await eventually(async()=>{try{return (await fetch(url)).status===200}catch{return false}},15000)}
async function stopChild(proc){const c=children.find(x=>x[0]===proc); if(proc.exitCode===null&&proc.signalCode===null)proc.kill();await c[1];}
let proxy, browser;
function proxyService(){
 return http.createServer((req,res)=>{let buf=[];req.on("data",chunk=>buf.push(chunk));req.on("end",()=>{
   const raw=Buffer.concat(buf), item={method:req.method,url:req.url,headers:{key:req.headers["x-api-key"]==="local-fixture-key"},time:Date.now(),body:null};
   if(raw.length){try{item.body=JSON.parse(raw)}catch{item.body="invalid"}}
   // Do not store even official fixture passwords.
   if(item.body&&typeof item.body==="object"&&Object.hasOwn(item.body,"password"))item.body.password="[redacted fixture password]";
   trace.push(item);
   const upstream=http.request(base("portal")+req.url,{method:req.method,headers:req.headers}, r=>{
     item.response=r.statusCode; if (req.method==="POST" && req.url.endsWith("/points")) {const responseBody=[];r.on("data",c=>responseBody.push(c));r.on("end",()=>{try{item.receipt=JSON.parse(Buffer.concat(responseBody).toString())}catch{item.receipt=null}}); }
     res.writeHead(r.statusCode,r.headers);r.pipe(res)
   });
   upstream.on("error",()=>{item.transport="offline";res.writeHead(503);res.end("portal unavailable")});
   upstream.end(raw);
 })}).listen(ports.proxy,"127.0.0.1");
}
(async()=>{
  for(const port of Object.values(ports)) {
    const probe=http.createServer();await new Promise((ok,fail)=>{probe.once("error",fail);probe.listen(port,"127.0.0.1",()=>probe.close(ok))});
  }
  proxy=proxyService();
  const gameEnv={CROCODILE_DATABASE_URL:"sqlite:///"+db.replaceAll("\\","/"),RUDZYNG_BASE_URL:base("proxy")+"/api/",RUDZYNG_API_KEY:"local-fixture-key"};
  const game=server("game",gamePath,["server.py","--host","127.0.0.1","--port",String(ports.game)],gameEnv);
  await ready(base("game"));
  const portal=server("official",template,["testAPIserver.py"],{HOST:"127.0.0.1",PORT:String(ports.portal),GAME_URL:base("game")});
  await ready(base("portal"));
  browser=await chromium.launch({executablePath:process.env.CROCODILE_CHROMIUM_PATH});
  const contexts=[],pages=[];
  async function newPage(width,height){
    const c=await browser.newContext({viewport:{width,height},hasTouch:width<=768,
      deviceScaleFactor:width<450?3:width<=768?2:1});contexts.push(c);const p=await c.newPage();p.setDefaultTimeout(13000);
    p.on("pageerror",e=>pageerrors.push(e.message));p.on("request",r=>{if(r.headers()["x-api-key"]||Object.keys(r.headers()).some(x=>x==="referer"&&r.headers()[x].includes("sessionId=")))leaks.push(r.url())});
    pages.push(p);return p;
  }
  const a=await newPage(1280,720),g=await newPage(360,640),l=await newPage(568,320);
  // Real portal launch buttons, not a reconstruction.
  async function launch(p,mode,hint){
    let sid;
    const listener=r=>{if(r.url().startsWith(base("game")+"/start?"))sid=new URL(r.url()).searchParams.get("sessionId")};
    p.on("request",listener);await p.goto(base("portal"));await p.locator("button[value="+mode+"]").click();
    await p.waitForFunction(t=>document.getElementById("name-hint")?.textContent===t,hint);
    assert.ok(sid);p.off("request",listener);assert.equal(new URL(p.url()).search,"");
    assert.ok(!JSON.stringify(await p.evaluate(()=>[Object.entries(sessionStorage),Object.entries(localStorage)])).includes(sid));
    return sid;
  }
  const aId=await launch(a,"logged","Баллы на Рудзынге: 6"),gId=await launch(g,"anonymous","Гость · без рейтинга");
  assert.notEqual(aId,gId);
  assert.equal(await a.locator("#player-name").inputValue(),"Вася");
  await g.locator("#player-name").fill("Гость QA");
  await l.goto(base("game"));await l.locator("#player-name").fill("Локальный QA");
  await a.locator("#open-create").click();await a.locator("#topics label").first().click();await a.locator("#create-submit").click();await a.locator("#lobby-code").waitFor();
  const code=(await a.locator("#lobby-code").innerText()).trim();assert.match(code,/^[A-Z]{4}$/);
  for(const p of [g,l]) {await p.locator("#open-join").click();await p.locator("#room-code-input").fill(code);await p.locator("#join-submit").click();await p.locator("#screen-lobby").waitFor()}
  await a.waitForFunction(()=>document.querySelectorAll("#player-list li").length===3);
  stages.push({step:"launches",distinctSessions:true,guestAnonymous:true,name:"Вася",initialPoints:6});
  await a.locator("#start-game").click();
  const plans=[[a,[g,2],[l,0]],[g,[a,0],[l,3]],[l,[g,3],[a,1]]],words=[];
  const paper=p=>p.locator("canvas[data-paper]");
  const near=(pixel,color)=>pixel.slice(0,3).every((n,i)=>Math.abs(n-color[i])<=18);
  const WHITE=[255,255,255], RED=[214,56,67];
  async function pixel(p,x=.5,y=.45){
    return await paper(p).evaluate((c,xy)=>Array.from(c.getContext("2d").getImageData(
      Math.min(c.width-1,Math.floor(c.width*xy[0])),Math.min(c.height-1,Math.floor(c.height*xy[1])),1,1).data),[x,y]);
  }
  async function colorEvery(color,x=.5,y=.45) {
    await eventually(async()=>{for(const p of pages){if(!await paper(p).isVisible()||!near(await pixel(p,x,y),color))return false;}return true;});
  }
  async function extents(p,label){
    const metric=await p.evaluate(()=>({w:document.documentElement.clientWidth,h:document.documentElement.clientHeight,
       sw:document.documentElement.scrollWidth,sh:document.documentElement.scrollHeight,sx:scrollX,sy:scrollY}));
    assert.ok(metric.sw<=metric.w+1 && metric.sh<=metric.h+1 && metric.sx===0 && metric.sy===0,
       "page scroll "+label+" "+JSON.stringify(metric));
    return metric;
  }
  async function gesture(p,{x0=.2,x1=.8,y=.45,touch=p!==a}={}){
    const c=paper(p);await c.waitFor();await c.scrollIntoViewIfNeeded();
    const box=await c.boundingBox(); assert.ok(box.width>40&&box.height>25);
    assert.ok(Math.abs(box.width/box.height-4/3)<0.035,"aspect "+JSON.stringify(box));
    const point=x=>({x:box.x+box.width*x,y:box.y+box.height*y});
    const p0=point(x0),p1=point(x1);
    // Use real Playwright mouse and Chromium CDP touch actions, not JS pointer injection.
    const hit=await p.evaluate(({x,y})=>document.elementFromPoint(x,y)?.matches("canvas[data-paper]")===true,p0);
    assert.ok(hit,"canvas visible/hittable at start of actual gesture");
    const scrollState=()=>p.evaluate(()=>({document:[scrollX,scrollY],main:[document.querySelector(".game-main")?.scrollLeft,document.querySelector(".game-main")?.scrollTop]}));
    const startScroll=await scrollState();
    const activeArtist=await p.locator("[data-croc-canvas]").getAttribute("data-drawing")!==null;
    if(touch){
      const session=await p.context().newCDPSession(p);
      try {
        await session.send("Input.dispatchTouchEvent",{type:"touchStart",touchPoints:[{...p0,id:1}]});
        for(let i=1;i<=8;i++){const pt=point(x0+(x1-x0)*i/8);await session.send("Input.dispatchTouchEvent",{type:"touchMove",touchPoints:[{...pt,id:1}]});await pause(24);}
        await session.send("Input.dispatchTouchEvent",{type:"touchEnd",touchPoints:[]});
      }finally{await session.detach();}
    }else{
      await p.mouse.move(p0.x,p0.y);await p.mouse.down();await p.mouse.move(p1.x,p1.y,{steps:10});await p.mouse.up();
    }
    const endScroll=await scrollState();
    assert.deepEqual(endScroll.document,startScroll.document,"gesture must not scroll document");
    if(touch && activeArtist)assert.deepEqual(endScroll.main,startScroll.main,"artist touch must not scroll the inner game panel");
  }
  let round=0;
  for(const [artist,...guessers] of plans){
    round++;
    const first=artist.locator("#word-options button").first();await first.waitFor();
    const word=(await first.textContent()).trim();words.push(word);await first.click();
    for(const [p] of guessers)await p.locator("#guess-input").waitFor();
    await colorEvery(WHITE);
    assert.equal(await artist.locator("[data-tools]").isVisible(),true);
    for(const [p] of guessers)assert.equal(await p.locator("[data-tools]").isHidden(),true);
    // An unauthorized spectator gesture cannot mark the shared canvas.
    await gesture(guessers[0][0],{y:.72});
    await colorEvery(WHITE,.5,.72);
    await artist.locator('[data-color="#D63843"]').click();
    await artist.locator('[data-width="0.04"]').click();
    await gesture(artist);
    await colorEvery(RED);
    // Snapshot exact paper samples and geometry, compare normalized coordinates across different DPRs.
    const samples=[];
    for (const p of pages) samples.push({
      viewport:p.viewportSize(), paper:await paper(p).evaluate(c=>({width:c.width,height:c.height,rat:c.width/c.height})),
      pixel:await pixel(p), document:await extents(p,"round "+round)
    });
    stages.push({step:"drawing",round,input:artist===a?"mouse":"CDP touch",samples});
    if(round===1){
      await a.screenshot({path:path.join(dir,label+"-desktop-art.png")});
      // Refresh artist AND viewer independently while the round is active.
      // Keep original secret word, drawing, participant role and remaining timer.
      const visibleTimer=Number(await artist.locator("#timer-value").innerText());
      await artist.reload();await artist.locator("#word-current").waitFor();
      assert.equal((await artist.locator("#artist-word").innerText()).trim(),word);
      await eventually(async()=>await artist.locator("[data-tools]").isVisible() && near(await pixel(artist),RED));
      assert.ok(Number(await artist.locator("#timer-value").innerText())<=visibleTimer);
      const viewer=guessers[0][0];await viewer.locator("#request-hint").click();await viewer.waitForFunction(()=>document.querySelectorAll("#hint-list li").length===1);
      await viewer.reload();await viewer.locator("#guess-input").waitFor();
      await eventually(async()=>await viewer.locator("#hint-list li").count()===1&&near(await pixel(viewer),RED));
      assert.equal(await viewer.locator("#word-current").isHidden(),true);
      assert.equal(await viewer.locator("[data-tools]").isHidden(),true);
      await colorEvery(RED);
      stages.push({step:"refresh artist and viewer",wordPreserved:true,rolePreserved:true,drawingPreserved:true,hintCount:1,timerDidNotReset:true});
      await artist.locator('[data-tool="eraser"]').click();
      await gesture(artist,{x0:.42,x1:.58});
      await colorEvery(WHITE);
      // Re-create a visible mark after erasing, and check clear confirmation.
      await artist.locator('[data-color="#D63843"]').click();
      await gesture(artist);
      await colorEvery(RED);
      await artist.locator("[data-clear]").click();
      await artist.locator("[data-cancel]").click();await colorEvery(RED);
      await artist.locator("[data-clear]").click();await artist.locator("[data-confirm]").click();
      await colorEvery(WHITE);
      stages.push({step:"eraser and clear",allViewers:true,cancelPreserved:true});
    }
    if(round===2) await g.screenshot({path:path.join(dir,label+"-phone-art.png")});
    // Leave the mark present when ending other rounds; next round checked white above.
    for(let i=0;i<guessers.length;i++){
      const [p,h]=guessers[i];const before=round===1&&i===0?1:0;
      assert.equal(await p.locator("#hint-list li").count(),before);
      for(let j=before;j<h;j++){await p.locator("#request-hint").click();await p.waitForFunction(n=>document.querySelectorAll("#hint-list li").length===n,j+1);}
      for(const [other] of guessers.slice(i+1))assert.equal(await other.locator("#hint-list li").count(),0);
    }
    await pause(1250);
    // Sequential guesses, await first confirmation before last ends the round.
    for(const [p,h] of guessers){
      const input=p.locator("#guess-input");await input.fill(word);await p.locator("#guess-submit").click();
      if(p===guessers[0][0])await p.waitForFunction(()=>document.getElementById("guess-feedback").textContent.includes("Верно!"));
    }
  }
  for(const p of pages){await p.locator("#screen-results").waitFor();assert.deepEqual(await p.locator("#results-list .score-value").allTextContents(),["4","4","4"]);}
  await g.locator("#portal-login-form").waitFor();
  await a.waitForFunction(()=>document.getElementById("portal-result-status").textContent.includes("5"));
  let rr=await records();assert.equal(rr.length,2);
  assert.deepEqual(rr.map(x=>x.points),[3,2]);assert.ok(rr.every(x=>x.login==="chert"&&x.sessionId===aId));
  stages.push({step:"registered match auto-submit",awards:rr.map(x=>x.points),pendingGuest:true,localPlayerNoScore:true});
  await g.locator("#portal-login").fill("test");await g.locator("#portal-password").fill("wrong");await g.locator("#portal-login-submit").click();
  await g.locator("#portal-login-error").waitFor();assert.equal((await records()).length,2);
  await g.locator("#portal-password").fill("123");await g.locator("#portal-login-submit").click();
  await eventually(async()=> (await records()).length===4);
  await g.waitForFunction(()=>document.getElementById("portal-result-status").textContent.includes("3"));
  rr=await records();const aa=rr.filter(x=>x.sessionId===aId), gg=rr.filter(x=>x.sessionId===gId);
  assert.deepEqual(aa.map(x=>x.points),[3,2]);assert.deepEqual(gg.map(x=>x.points),[2,1]);assert.ok(gg.every(x=>x.login==="test"));
  assert.ok(rr.every(x=>Number.isInteger(x.missionId)&&x.missionId>0&&Number.isInteger(x.deltatime)&&x.deltatime>=1 && x.deltatime<90));
  const posts=trace.filter(x=>x.method==="POST"&&x.url.endsWith("/points"));
  assert.equal(posts.length,4);assert.ok(posts.every(x=>x.headers.key&&Object.keys(x.body).sort().join(",")==="deltatime,missionId,points"));
  for(const post of posts){const prev=trace[trace.indexOf(post)-1];assert.equal(prev.method,"GET");assert.equal(prev.url,post.url.replace(/\/points$/,""));assert.equal(prev.response,200);assert.ok(prev.headers.key);assert.equal(post.receipt.result,"points saved");assert.ok(Number.isInteger(post.receipt.Points));}
  stages.push({step:"wire protocol",preflightGETSameId:4,receiptVerified:4,keys:"deltatime,missionId,points",apiSuffixNormalized:true});
  for (const [i,row] of rr.entries()) assert.deepEqual([row.missionId,row.points,row.deltatime],[posts[i].body.missionId,posts[i].body.points,posts[i].body.deltatime]);
  const profile=async sid=>(await fetch(base("portal")+"/api/sessions/"+sid)).json();
  assert.equal((await profile(aId)).points,11);assert.equal((await profile(gId)).points,3);
  await g.screenshot({path:path.join(dir,label+"-guest-credited.png")});
  await a.locator("#rematch").waitFor();
  assert.ok(await a.locator("#rematch").isEnabled());
  await a.locator("#rematch").click();
  await a.locator("#word-options button").first().waitFor();
  await a.locator("#word-options button").first().click();
  await colorEvery(WHITE);
  assert.equal((await records()).length,4);
  stages.push({step:"rematch blank",noOldPoints:true});
  await g.reload();await g.waitForFunction(()=>document.querySelector("#player-name")?.value==="Ломатель");
  await g.locator("#guess-input").waitFor();await colorEvery(WHITE);
  await pause(300);assert.equal((await records()).length,4);
  stages.push({step:"guest wrong login then valid and reload",guestAwards:[2,1],registeredAwards:[3,2],portalFinalPoints:[11,3],timeRecorded:rr.map(x=>x.deltatime),missionIds:rr.map(x=>x.missionId),words,rows:4});
  {
    const edit=server("edit",gamePath,["edit.py","--port",String(ports.edit)],{...gameEnv,RUDZYNG_TEACHER_AUTH:"session-claim-v1"});
    // Official fake has no teacher permission; even its test account cannot edit.
    await eventually(async()=>{try{return (await fetch(base("edit"))).status===403}catch{return false}});
    const ep=await newPage(390,844);
    assert.equal((await ep.goto(base("edit")+"/start?sessionId="+gId)).status(),403);
    assert.equal((await ep.request.get(base("edit")+"/missions.json")).status(),403);assert.equal(await ep.locator("form").count(),0);
    await ep.screenshot({path:path.join(dir,label+"-teacher-denied.png"),fullPage:true});
    stages.push({step:"official fixture cannot validate teacher role",registeredDenied:true,exportDenied:true});
    await stopChild(edit);
  }
  await stopChild(portal);
  const offline=await newPage(390,844);await offline.goto(base("game")+"/start?sessionId=local-portal-down");
  await offline.waitForFunction(()=>document.getElementById("name-hint").textContent.includes("недоступен"));
  await offline.locator("#player-name").fill("Без портала");await offline.locator("#open-create").click();await offline.locator("#topics label").first().click();
  await offline.locator("#create-submit").click();await offline.locator("#screen-lobby").waitFor();
  stages.push({step:"official portal unavailable",gameStillUsable:true});
  assert.deepEqual(pageerrors,[]);assert.deepEqual(leaks,[]);
  console.log("PASS",label,JSON.stringify(stages));
})().catch(err=>{console.error(err);process.exitCode=1;}).finally(async()=>{
  if(browser) await browser.close();
  for(const [proc] of children.reverse()){await stopChild(proc)}
  if(proxy) await new Promise(resolve=>proxy.close(resolve));
  fs.writeFileSync(path.join(dir,label+"-trace.json"),JSON.stringify({stages,trace,pageerrors,leaks},null,2));
});
