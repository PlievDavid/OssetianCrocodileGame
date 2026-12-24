// Real three-player drawing match; local fixture only. Measure before any scroll.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {chromium}=require(process.env.CROCODILE_PLAYWRIGHT_PATH||path.resolve(__dirname,'../output/playwright/runner/node_modules/playwright'));
const base=process.argv[2]||'http://127.0.0.1:53530';assert.equal(new URL(base).hostname,'127.0.0.1');
const out=process.env.CROCODILE_ROUND_LAYOUT_OUTPUT||path.resolve(__dirname,'../output/playwright/round-layout');
const strict=process.env.CROCODILE_ROUND_LAYOUT_STRICT!=='0';
const desktop=[[1280,720],[1366,768],[1440,900]],mobile=[[320,568],[360,640],[568,320],[768,1024]];
const evidence=[],translationChecks=[],menuChecks=[],insertionChecks=[],failures=[],errors=[];
async function snapshot(page,label,size,role,round,isMobile=false){
  const [w,h]=size;await page.setViewportSize({width:w,height:h});
  await page.evaluate(()=>{window.scrollTo(0,0);for(const n of document.querySelectorAll('.room-card, .card-inner, #screen-game, .game-main, .game-side, #score-list, #chat-log')){n.scrollTop=0;n.scrollLeft=0;}});
  await page.waitForTimeout(100);
  const facts=await page.evaluate(({role,isMobile})=>{
    const rect=el=>{const r=el.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height,right:r.right,bottom:r.bottom};};
    const hit=el=>{if(!el||!el.getClientRects().length)return {visible:false};const r=el.getBoundingClientRect();const pts=[[r.x+r.width/2,r.y+r.height/2],[r.x+r.width/2,r.top+Math.min(3,r.height/4)],[r.x+r.width/2,r.bottom-Math.min(3,r.height/4)],[r.left+Math.min(3,r.width/4),r.y+r.height/2],[r.right-Math.min(3,r.width/4),r.y+r.height/2]];return {...rect(el),visible:true,hit:pts.every(([x,y])=>el.contains(document.elementFromPoint(x,y)))};};
    const targets={};const add=(sel)=>{const el=document.querySelector(sel);targets[sel]=hit(el);};
    for(const sel of ['#round-number','#timer','#leave-game','[data-paper]'])add(sel);
    if(role==='artist'){
      add('#artist-word');add('#word-current');
      [...document.querySelectorAll('[data-tool],[data-clear],[data-color],[data-width]')].forEach((el,i)=>{const tag=el.getAttribute('data-tool')||el.getAttribute('data-color')||el.getAttribute('data-width')||(el.hasAttribute('data-clear')?'clear':'?');targets[`tool-${i}-${tag}`]=hit(el);});
    }else{
      add('#guess-input');add('#guess-submit');if(document.querySelector('[data-ossetian-target="guess-input"]'))add('[data-ossetian-target="guess-input"]');
    }
    const regions={};for(const sel of ['.room-card','.card-inner','#screen-game','.game-main','.game-side','#score-list','#chat-log']){const el=document.querySelector(sel);regions[sel]={...rect(el),sw:el.scrollWidth,cw:el.clientWidth,sh:el.scrollHeight,ch:el.clientHeight,xscroll:el.scrollLeft,yscroll:el.scrollTop};}
    const number=document.querySelector('#round-number'),cs=getComputedStyle(number),range=document.createRange();range.selectNodeContents(number);
    const numberText=range.getBoundingClientRect(),nr=number.getBoundingClientRect(),label=number.parentElement,lr=label.getBoundingClientRect();
    return {viewport:[innerWidth,innerHeight],document:[document.documentElement.scrollWidth,document.documentElement.scrollHeight],scroll:[scrollX,scrollY],targets,regions,number:{text:number.textContent,...rect(number),background:cs.backgroundColor,lineHeight:cs.lineHeight,fontSize:cs.fontSize,rangeHeight:numberText.height,rangeTop:numberText.top,eyebrowTop:lr.top,eyebrowBottom:lr.bottom,aligned:nr.height>=numberText.height*.75&&numberText.top>=lr.top-1&&numberText.bottom<=lr.bottom+1&&cs.backgroundColor==='rgba(0, 0, 0, 0)'},mascot: Boolean(document.querySelector('.poster-art img')?.getClientRects().length),poster:Boolean(document.querySelector('.poster')?.getClientRects().length),brand:Boolean(document.querySelector('.brand')?.getClientRects().length),masthead:Boolean(document.querySelector('#poster-title')?.getClientRects().length),hasTouch:navigator.maxTouchPoints>0,isMobile};
  },{role,isMobile});
  const bad=[];
  if(facts.document[0]>w+1||facts.document[1]>h+1||facts.scroll.some(v=>Math.abs(v)>1))bad.push('document overflow');
  if(facts.number.text!==String(round)||!facts.number.aligned)bad.push(`round number h=${facts.number.h}, text=${facts.number.rangeHeight}, bg=${facts.number.background}`);
  if(facts.mascot)bad.push('mascot visible during game');
  if(isMobile&&!facts.masthead)bad.push('mobile game masthead hidden');
  const tools=Object.entries(facts.targets).filter(([k])=>k.startsWith('tool-'));
  if(role==='artist'&&tools.length!==20)bad.push(`tools ${tools.length}/20`);
  const board=facts.targets['[data-paper]'];if(!board.visible||Math.abs(board.w/board.h-4/3)>.02)bad.push('board aspect');
  if(!isMobile){
    if(!facts.brand)bad.push('desktop brand hidden');
    for(const [key,t] of Object.entries(facts.targets))if(!t.visible||!t.hit)bad.push(`initial ${key}`);
    for(const sel of ['.room-card','.card-inner','#screen-game','.game-main']){const r=facts.regions[sel];if(r.sh>r.ch+1||r.sw>r.cw+1||r.xscroll||r.yscroll)bad.push(`${sel} scroll ${r.sw}x${r.sh}/${r.cw}x${r.ch}`);}
  }
  if(role==='artist'){
    for(const [key,t] of tools)if(!t.visible||t.w<43.5||t.h<43.5)bad.push(`touch target ${key} ${t.w}x${t.h}`);
  }
  evidence.push({label,role,round,w,h,facts,bad});
  failures.push(...bad.map(x=>`${label} ${w}x${h}: ${x}`));
  console.log(`${label} ${w}x${h}: doc ${facts.document.join('x')}, board ${Math.round(board.w)}x${Math.round(board.h)}, round-number ${facts.number.h}px (text ${facts.number.rangeHeight}px), ${bad.length?bad.join('; '):'PASS'}`);
  await page.screenshot({path:path.join(out,`${label}-${w}x${h}.png`),animations:'disabled'});
}
async function line(page,touch,y){
  const board=page.locator('[data-paper]');await board.scrollIntoViewIfNeeded();const b=await board.boundingBox();
  const pts=Array.from({length:13},(_,i)=>({x:b.x+b.width*(.17+.66*i/12),y:b.y+b.height*y}));
  if(touch){const cdp=await page.context().newCDPSession(page);try{await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[pts[0]]});for(const p of pts.slice(1))await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[p]});await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});}finally{await cdp.detach();}}
  else{await page.mouse.move(pts[0].x,pts[0].y);await page.mouse.down();await page.mouse.move(pts[12].x,pts[12].y,{steps:12});await page.mouse.up();}
}
async function pixel(page,y){await page.waitForFunction(y=>{const c=document.querySelector('[data-paper]');const d=c.getContext('2d').getImageData(Math.round((c.width-1)*.5),Math.round((c.height-1)*y),1,1).data;return d[3]>200&&Math.min(...d.slice(0,3))<200;},y);}
async function testTranslation(page,round,touch){
  const cards=page.locator('#word-options .artist-option-card');
  if(!await cards.count())return; // exact baseline has no translation UI yet.
  assert.equal(await cards.count(),3);
  const choices=touch?mobile:desktop;
  const original=page.viewportSize();
  for(const [w,h] of choices){
    await page.setViewportSize({width:w,height:h});
    await page.evaluate(()=>{window.scrollTo(0,0);document.querySelector('.game-main').scrollTop=0;});
    const card=cards.first(), word=card.locator('.word-option'), details=card.locator('.artist-translation'), summary=details.locator('summary'), text=details.locator('.artist-translation-text');
    if(touch){
      if(await details.evaluate(el=>el.open))await summary.tap();
      await summary.tap();
    }else{
      await page.mouse.move(0,0);await word.hover();
    }
    await page.waitForFunction(()=>document.querySelector('#word-options .artist-option-card:first-child .artist-translation').open);
    assert.ok((await text.innerText()).trim(),'missing disclosed translation');
    assert.equal(await page.locator('#word-options .artist-translation[open]').count(),1);
    assert.ok(await page.locator('#choice-panel').isVisible(),'translation selected a word');
    const touchKeys=[];
    for(const selector of ['.artist-option-card:first-child .word-option','.artist-option-card:last-child .word-option','.artist-option-card:first-child summary','.artist-option-card:nth-child(2) summary','.artist-option-card:last-child summary','.artist-option-card:first-child .artist-translation-text']){
      const el=page.locator('#word-options '+selector);if(touch)await el.scrollIntoViewIfNeeded();
      const m=await el.evaluate(el=>{const r=el.getBoundingClientRect();return {selector:el.tagName,w:r.width,h:r.height,hit:el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)),page:[scrollX,scrollY]};});
      assert.ok(m.hit&&m.page.every(n=>n===0),`translation control ${selector} ${w}x${h}: ${JSON.stringify(m)}`);touchKeys.push(m);
    }
    if(!touch){
      const m=await page.locator('.game-main').evaluate(el=>({sh:el.scrollHeight,ch:el.clientHeight,sw:el.scrollWidth,cw:el.clientWidth}));
      assert.ok(m.sh<=m.ch+1&&m.sw<=m.cw+1,`desktop translation layout requires scroll (${w}x${h}): ${JSON.stringify(m)}`);
    }
    await page.screenshot({path:path.join(out,`round${round}-translation-${w}x${h}.png`),animations:'disabled'});
    if(touch)await summary.tap();else await summary.click();
    assert.ok(!(await details.evaluate(el=>el.open)),'summary did not close translation');
    if(!touch){await word.focus();await page.waitForFunction(()=>document.querySelector('#word-options .artist-option-card:first-child .artist-translation').open);}
    assert.ok(await page.locator('#choice-panel').isVisible(),'summary changed the phase');
    translationChecks.push({round,w,h,touch,keys:touchKeys,phasePreserved:true});
  }
  await page.setViewportSize(original);
}
async function menu(page,state){
  const facts=await page.evaluate(()=>{
    const mascot=document.querySelector('.poster-art img'),title=document.querySelector('#poster-title');
    const r=mascot.getBoundingClientRect();return {w:r.width,h:r.height,mascot:mascot.getClientRects().length>0&&r.width>0&&r.height>0,masthead:title.getClientRects().length>0};
  });
  assert.ok(facts.mascot&&facts.masthead,`${state}: mascot or title disappeared outside game`);
  menuChecks.push({state,...facts,viewport:page.viewportSize()});
  await page.screenshot({path:path.join(out,'menu-'+state+'.png'),animations:'disabled'});
}
async function insertion(page,input,touch,tag){
  const key=page.locator(`[data-ossetian-target="${input}"]`);if(!await key.count())return;
  const el=page.locator('#'+input);await el.fill('тест');
  await el.evaluate(el=>{el.focus();el.setSelectionRange(1,1);});
  if(touch)await key.tap();else await key.click();
  assert.equal(await el.inputValue(),'тӕест',`${tag}: real ӕ button insertion`);
  const scroll=await page.evaluate(()=>[scrollX,scrollY]);assert.deepEqual(scroll,[0,0]);
  insertionChecks.push({tag,touch,viewport:page.viewportSize(),value:await el.inputValue(),scroll});
  await el.fill('тест');
}
async function main(){
  fs.mkdirSync(out,{recursive:true});
  const browser=await chromium.launch(process.env.CROCODILE_CHROMIUM_EXECUTABLE?{executablePath:process.env.CROCODILE_CHROMIUM_EXECUTABLE}:{channel:'msedge'});
  const players=[];
  try{
    for(let i=0;i<3;i++){const touch=i===2;const ctx=await browser.newContext({viewport:{width:touch?360:1280,height:touch?640:720},isMobile:touch,hasTouch:touch,deviceScaleFactor:touch?3:1,reducedMotion:'reduce'});await ctx.route('**/*',r=>new URL(r.request().url()).hostname==='127.0.0.1'?r.continue():r.abort());const p=await ctx.newPage();p.setDefaultTimeout(15000);p.on('pageerror',err=>errors.push(err.message));players.push(p);await p.goto(base);if(i===0||i===2){await menu(p,i===0?'desktop-home':'mobile-home');await insertion(p,'player-name',touch,i===0?'desktop-name':'mobile-name');}await p.locator('#player-name').fill('Игрок '+(i+1));if(!i){await p.locator('#open-create').click();await p.locator('#topics label').first().click();await menu(p,'desktop-create');await p.locator('#create-submit').click();}else{await p.locator('#open-join').click();await p.locator('#room-code-input').fill(await players[0].locator('#lobby-code').innerText());await p.locator('#join-submit').click();}await p.locator('#screen-lobby').waitFor();if(i===0||i===2)await menu(p,i===0?'desktop-lobby':'mobile-lobby');}
    await players[0].waitForFunction(()=>document.querySelectorAll('#player-list li').length===3);await players[0].locator('#start-game').click();
    for(let n=1;n<=3;n++){
      const a=players[n-1];const opt=a.locator('#word-options .word-option').first();await opt.waitFor();await testTranslation(a,n,n===3);const word=(await opt.innerText()).trim();await opt.click();await a.locator('[data-tools]').waitFor();
      const others=players.filter(p=>p!==a);await Promise.all(others.map(p=>p.waitForFunction(()=>!document.querySelector('#guess-input').disabled)));
      if(n===1||n===2){
        const g=others.find(p=>p!==players[2]);await g.locator('#guess-input').fill('тест');
        for(const size of desktop){await snapshot(a,`round${n}-desktop-artist`,size,'artist',n);await snapshot(g,`round${n}-desktop-guesser`,size,'guesser',n);await insertion(g,'guess-input',false,`round${n}-desktop-guess-${size.join('x')}`);}
        await a.setViewportSize({width:1280,height:720});await a.locator('[data-tool="brush"]').click();await line(a,false,.33);await Promise.all(players.map(p=>pixel(p,.33)));
        if(n===1)for(const size of mobile){await snapshot(players[2],'round1-mobile-guesser',size,'guesser',n,true);await insertion(players[2],'guess-input',true,`round1-mobile-guess-${size.join('x')}`);}
      }else{
        for(let i=0;i<mobile.length;i++){await snapshot(a,'round3-mobile-artist',mobile[i],'artist',n,true);await a.locator('[data-tool="brush"]').click();const y=.15+.2*i;await line(a,true,y);await Promise.all(players.map(p=>pixel(p,y)));}
      }
      for(const p of others){await p.locator('#guess-input').fill(word);await p.locator('#guess-submit').click();}
    }
    await players[0].locator('#screen-results').waitFor();assert.deepEqual(errors,[]);
    console.log(`COMPLETE ${evidence.length} measured states, ${failures.length} failure conditions, ${translationChecks.length} translation layout scenarios, desktop mouse and four mobile touch lines replicated to 3 players, real three rounds, Edge ${browser.version()}`);
    if(strict)assert.deepEqual(failures,[],'round layout');
  }finally{fs.writeFileSync(path.join(out,'measurements.json'),JSON.stringify({evidence,translationChecks,menuChecks,insertionChecks,failures,errors},null,2));await browser.close();}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
