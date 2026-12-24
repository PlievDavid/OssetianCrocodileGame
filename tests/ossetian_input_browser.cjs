/* Use the normal local game's server.py --port 53471 (synthetic SQLite). */
const assert=require("node:assert/strict"),path=require("node:path"),fs=require("node:fs");
const { chromium }=require(process.env.CROCODILE_PLAYWRIGHT_PATH||path.resolve(__dirname,"../output/playwright/runner/node_modules/playwright"));
const base=process.argv[2]||"http://127.0.0.1:53471",letter="\u04D5";
assert.equal(new URL(base).hostname,"127.0.0.1");
const out=process.env.CROCODILE_INPUT_SHOTS;
async function view(p,selector){await p.locator(selector).waitFor({state:"visible"});}
const selector=id=>"[data-ossetian-target="+id+"]";
async function select(p,id,start,end=start) {await p.locator("#"+id).evaluate((el,range)=>{el.focus();el.setSelectionRange(...range);},[start,end]);}
async function state(p,id){return p.locator("#"+id).evaluate(el=>({value:el.value,start:el.selectionStart,end:el.selectionEnd,focused:document.activeElement===el}));}
async function expectState(p,id,value,caret,selectionEnd=caret){
 assert.deepEqual(await state(p,id),{value,start:caret,end:selectionEnd,focused:true});
}
async function snap(p,name){if(out){fs.mkdirSync(out,{recursive:true});await p.screenshot({path:path.join(out,name+".png"),fullPage:true,animations:"disabled"})}}
(async()=>{
 const browser=await chromium.launch(process.env.CROCODILE_CHROMIUM_PATH?{executablePath:process.env.CROCODILE_CHROMIUM_PATH}:{channel:"msedge"});
 const errors=[],pages=[];
 try{
   for(const [w,h,touch] of [[1280,720,false],[360,640,true],[320,568,false]]){
     const ctx=await browser.newContext({viewport:{width:w,height:h},hasTouch:touch,isMobile:touch,deviceScaleFactor:touch?3:1});
     const p=await ctx.newPage();p.on("pageerror",e=>errors.push(e.message));p.setDefaultTimeout(15000);await p.goto(base);pages.push(p);
     assert.deepEqual(await p.locator("button[data-ossetian-target]").evaluateAll(bs=>bs.map(b=>[b.dataset.ossetianTarget,b.type,b.textContent.codePointAt(0)])),[["player-name","button",0x04D5],["guess-input","button",0x04D5]]);
   }
   const [host,mobile,third]=pages, id="player-name", field=host.locator("#"+id), key=host.locator(selector(id));
   // Beginning, middle, end, selection, all with actual pointer clicks.
   for(const [before,from,to,after,caret] of [["abc",0,0,"ӕabc",1],["abc",1,1,"aӕbc",2],["abc",3,3,"abcӕ",4],["abcd",1,3,"aӕd",2]]){
     await field.fill(before);await select(host,id,from,to);await key.click();await expectState(host,id,after,caret);
   }
   // Keyboard focus, activation and focus/caret return, no form submission.
   for(const press of ["Enter","Space"]){
     await field.fill("abc");await select(host,id,1,2);await host.keyboard.press("Tab");
     assert.ok(await key.evaluate(e=>document.activeElement===e));
     await host.keyboard.press(press);await expectState(host,id,"aӕc",2);await view(host,"#screen-home");
   }
   // Preserve the name's existing 32 code-point cap (astral characters included).
   await field.fill("😀".repeat(32));await select(host,id,64);await key.click();await expectState(host,id,"😀".repeat(32),64);
   await select(host,id,0,2);await key.click();await expectState(host,id,letter+"😀".repeat(31),1);
   await field.fill("Хост");
   await mobile.locator("#player-name").fill("Двид");await select(mobile,id,1);await mobile.locator(selector(id)).tap();
   await expectState(mobile,id,"Дӕвид",2);await view(mobile,"#screen-home");await snap(mobile,"name-touch-360x640");
   await third.locator("#player-name").fill("Участник");await third.locator(selector(id)).click();await expectState(third,id,"Участникӕ",9);
   // Observable disabled/readonly behaviour; simulated portal state only here.
   await third.locator("#player-name").evaluate(e=>e.readOnly=true);
   await third.waitForFunction(()=>document.querySelector('[data-ossetian-target="player-name"]').disabled);
   await third.locator("#player-name").evaluate(e=>e.readOnly=false);
   await third.waitForFunction(()=>!document.querySelector('[data-ossetian-target="player-name"]').disabled);

   await host.locator("#open-create").click();await host.locator("#topics label").filter({hasText:"Животные"}).click();
   await host.locator("#create-submit").click();await view(host,"#screen-lobby");
   const code=(await host.locator("#lobby-code").innerText()).trim();
   for(const p of [mobile,third]){await p.locator("#open-join").click();await p.locator("#room-code-input").fill(code);await p.locator("#join-submit").click();await view(p,"#screen-lobby")}
   await host.waitForFunction(()=>document.querySelectorAll("#player-list li").length===3);
   for(const p of pages)assert.ok((await p.locator("#player-list").innerText()).includes("Дӕвид"));
   await host.locator("#start-game").click();
   let tested=false,evidence=[];
   // Each round's options draw from the per-room deck. All three rounds offer
   // nine of ten animal missions and several contain the requested letter.
   for(let r=1;r<=3;r++){
     const ai=await Promise.race(pages.map((p,i)=>p.waitForFunction(n=>document.querySelector("#round-number")?.textContent===String(n)&&!document.querySelector("#choice-panel").hidden,r).then(()=>i)));
     const artist=pages[ai],guessers=pages.filter(p=>p!==artist),choices=await artist.locator("#word-options button").allTextContents();
     const word=choices.find(w=>w.includes(letter))||choices[0];
     await artist.locator("#word-options button").filter({hasText:word}).first().click();
     for(const p of guessers)await view(p,"#guess-input");
     if(!tested&&word.includes(letter)){
       const p=guessers.includes(mobile)?mobile:guessers[0], guess=p.locator("#guess-input"), button=p.locator(selector("guess-input"));
       await guess.fill("a".repeat(80));await select(p,"guess-input",80);await button.click();await expectState(p,"guess-input","a".repeat(80),80);
       await select(p,"guess-input",0,1);await button.click();await expectState(p,"guess-input",letter+"a".repeat(79),1);
       await guess.fill("");assert.ok(await p.locator("#guess-submit").isDisabled());
       await select(p,"guess-input",0);await button.click();await expectState(p,"guess-input",letter,1);assert.ok(await p.locator("#guess-submit").isEnabled());
       const index=word.indexOf(letter), without=word.slice(0,index)+word.slice(index+1);
       await guess.fill(without);await select(p,"guess-input",index);
       if(p===mobile)await button.tap();else {await p.keyboard.press("Tab");assert.ok(await button.evaluate(e=>document.activeElement===e));await p.keyboard.press("Enter");}
       await expectState(p,"guess-input",word,index+1);assert.ok(await p.locator("#guess-submit").isEnabled());
       assert.equal(await p.locator("#guess-feedback").textContent(),""); // insertion has not submitted
       await snap(p,"answer-with-ossetian-letter");
       await p.locator("#guess-submit").click();await p.waitForFunction(()=>document.querySelector("#guess-feedback").textContent.includes("Верно!"));
       assert.ok(await p.locator(selector("guess-input")).isDisabled());
       const other=guessers.find(x=>x!==p);await other.locator("#guess-input").fill(word);await other.locator("#guess-submit").click();
       evidence.push({round:r,word,viewport:p.viewportSize(),insertedCodepoint:word.codePointAt(index),guessAccepted:true});
       tested=true;
     }else{
       for(const p of guessers){await p.locator("#guess-input").fill(word);await p.locator("#guess-submit").click()}
     }
   }
   assert.ok(tested,"letter-containing mission must be offered by existing seed deck");
   for(const p of pages){await view(p,"#screen-results");assert.deepEqual(await p.locator("#results-list .score-value").allTextContents(),["4","4","4"])}
   assert.deepEqual(errors,[]);
   console.log("PASS Ossetian keyboard: U+04D5 only; mouse begin/middle/end/selection, Tab Enter+Space, 32 codepoint and maxlength80, actual mobile tap, lobby name and real answer:",JSON.stringify(evidence));
 }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1});
