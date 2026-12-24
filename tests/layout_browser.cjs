// Actual Socket.IO game, 8 browsers, long guess chat, and a pending C5 portal receipt.
// Start tests/serve_results_fixture.py in the same checkout first (loopback only).
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.env.CROCODILE_PLAYWRIGHT_PATH || path.resolve(__dirname,'../output/playwright/runner/node_modules/playwright'));
const base=process.argv[2] || 'http://127.0.0.1:53430';
if(new URL(base).hostname!=='127.0.0.1') throw Error('Use local C5 fixture only');
const output=process.env.CROCODILE_LAYOUT_OUTPUT || path.resolve(__dirname,'../output/playwright/layout');
const strict=process.env.CROCODILE_LAYOUT_STRICT!=='0';
const sizes=[[320,568],[360,640],[568,320],[768,1024],[1280,720]];
const findings=[];
const errors=[];
const unreachable=[];
const mustFit=[];
const shot=process.env.CROCODILE_LAYOUT_SHOTS==='1';
async function snapshot(page,label,initial,reachable=initial) {
  const original=page.viewportSize();
  // Insertion keys are part of the corresponding input's layout, when present.
  for(const [input,key] of [['#player-name','[data-ossetian-target="player-name"]'],['#guess-input','[data-ossetian-target="guess-input"]']]){
    if(await page.locator(key).count()){
      if(initial.includes(input)) initial=[...initial,key];
      if(reachable.includes(input)) reachable=[...reachable,key];
    }
  }
  for(const [w,h] of sizes){
    await page.setViewportSize({width:w,height:h});
    await page.evaluate(()=>{
      window.scrollTo(0,0);
      document.querySelectorAll('.room-card, .card-inner > [data-screen], .game-main, .game-side, #player-list, #results-list, #portal-result, #score-list, #chat-log').forEach(el=>{el.scrollTop=0;el.scrollLeft=0;});
    });
    await page.waitForTimeout(70);
    const inspect=(sels)=>page.evaluate(keys=>{
      const d=document.documentElement;
      function measure(s) {
        const el=document.querySelector(s);
        if(!el || el.hidden || getComputedStyle(el).display==='none' || !el.getClientRects().length) return {hidden:true};
        const r=el.getBoundingClientRect();const hit=el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
        const boardEdges = s!=='[data-paper]' || [[r.x+r.width/2,r.top+3],[r.x+r.width/2,r.bottom-3],[r.left+3,r.y+r.height/2],[r.right-3,r.y+r.height/2]].every(([x,y])=>el.contains(document.elementFromPoint(x,y)));
        return {ok:r.width>0&&r.height>0&&r.x>=-1&&r.y>=-1&&r.right<=innerWidth+1&&r.bottom<=innerHeight+1&&hit&&boardEdges,x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height),hit,sw:el.scrollWidth,cw:el.clientWidth,sh:el.scrollHeight,ch:el.clientHeight};
      }
      return {viewport:[innerWidth,innerHeight],doc:[d.scrollWidth,d.scrollHeight],scroll:[scrollX,scrollY],targets:Object.fromEntries(keys.map(key=>[key,measure(key)]))};
    },sels);
    const immediate=await inspect(initial);
    // For long content the target may scroll inside its own region but the document must stay fixed.
    const after={};
    for(const s of reachable){
      const loc=page.locator(s).first();
      if(await loc.count() && await loc.isVisible()){
        await loc.evaluate(el=>el.scrollIntoView({block:'nearest',inline:'nearest',behavior:'instant'}));
        const m=await inspect([s]); after[s]={...m.targets[s],pageScroll:m.scroll};
        if (/\sli:/.test(s)) {
          // Oversize text rows are valid: prove both their top and bottom can be read
          // inside the nested list, even if a single screen cannot show the whole row.
          const edges=[];
          for (const edge of ['start','end']) {
            await loc.evaluate((el,edge)=>el.scrollIntoView({block:edge,inline:'nearest',behavior:'instant'}),edge);
            edges.push(await loc.evaluate((el,edge)=>{
              const r=el.getBoundingClientRect();let left=Math.max(0,r.left),right=Math.min(innerWidth,r.right),top=Math.max(0,r.top),bottom=Math.min(innerHeight,r.bottom);
              for(let a=el.parentElement;a&&a!==document.documentElement;a=a.parentElement){const cs=getComputedStyle(a),ar=a.getBoundingClientRect();if(/auto|scroll|clip|hidden/.test(cs.overflowX)){left=Math.max(left,ar.left+a.clientLeft);right=Math.min(right,ar.left+a.clientLeft+a.clientWidth);}if(/auto|scroll|clip|hidden/.test(cs.overflowY)){top=Math.max(top,ar.top+a.clientTop);bottom=Math.min(bottom,ar.top+a.clientTop+a.clientHeight);}}
              const pointY=edge==='start'?r.top+Math.min(5,r.height/2):r.bottom-Math.min(5,r.height/2);const pointX=(left+right)/2;
              return {edge,height:Math.round(bottom-top),hit:right>left+3&&bottom>top+3&&pointY>=top-1&&pointY<=bottom+1&&el.contains(document.elementFromPoint(pointX,pointY)),scroll:[scrollX,scrollY]};
            },edge));
          }
          after[s]={...after[s],ok:edges.every(e=>e.hit&&e.height>=10&&e.scroll.every(n=>Math.abs(n)<=1)),edges};
        }
      } else after[s]={hidden:true};
    }
    const wheels={};
    if(label.includes('long-chat')){
      for(const s of ['#score-list','#chat-log']){
        const loc=page.locator(s);await loc.evaluate(el=>el.scrollTop=0);
        const point=await loc.evaluate(el=>{const r=el.getBoundingClientRect();const x=r.x+r.width/2,y=r.y+r.height/2;return {x,y,hit:el.contains(document.elementFromPoint(x,y)),scrollable:el.scrollHeight>el.clientHeight+1,h:el.clientHeight};});
        if(point.hit&&point.scrollable){await page.mouse.move(point.x,point.y);await page.mouse.wheel(0,120);await page.waitForTimeout(70);}
        const end=await loc.evaluate(el=>({offset:el.scrollTop,page:[scrollX,scrollY]}));wheels[s]={...point,...end};
        if(!point.hit || (point.scrollable&&end.offset<=0) || end.page.some(n=>Math.abs(n)>1)) mustFit.push(`${label} ${w}x${h}: wheel ${s} ${JSON.stringify(wheels[s])}`);
      }
    }
    const visual=await page.evaluate(()=>{
      const poster=document.querySelector('.poster');const title=document.querySelector('#poster-title');
      let titleFits=true;
      if(poster.getClientRects().length&&getComputedStyle(poster).display!=='none'){
        const p=poster.getBoundingClientRect(),range=document.createRange();range.selectNodeContents(title);
        titleFits=[...range.getClientRects()].filter(r=>r.width>0).every(r=>r.left>=p.left-1&&r.right<=p.right+1);
      }
      const name=[...document.querySelectorAll('#score-list .player-name')].find(el=>el.textContent.startsWith('Гость '));
      let nameFits=true;
      if(name&&name.getClientRects().length){
        const first=name.firstChild;const range=document.createRange();range.setStart(first,0);range.setEnd(first,5);
        nameFits=range.getClientRects().length===1;
      }
      return {titleFits,nameFits};
    });
    if(!visual.titleFits) mustFit.push(`${label} ${w}x${h}: clipped title`);
    if(!visual.nameFits) mustFit.push(`${label} ${w}x${h}: guest name broken within first word`);
    const item={label,w,h,immediate,after,wheels,visual}; findings.push(item);
    const docOK=immediate.doc[0]<=w+1&&immediate.doc[1]<=h+1;
    const hidden=Object.entries(immediate.targets).filter(([k,v])=>v.hidden||!v.ok).map(([k])=>k);
    const bad=Object.entries(after).filter(([k,v])=>v.hidden||!v.ok||!v.pageScroll||v.pageScroll.some(x=>Math.abs(x)>1)).map(([k])=>k);
    if(!docOK) mustFit.push(`${label} ${w}x${h}: doc=${immediate.doc.join('x')}`);
    const critical=hidden.filter(key=>['#timer','#leave-game','#leave-results','#rematch','#leave-room','#start-game','#copy-code'].includes(key));
    if(critical.length) mustFit.push(`${label} ${w}x${h}: initially critical=${critical.join(',')}`);
    if(hidden.length) unreachable.push(`${label} ${w}x${h}: initial=${hidden.join(',')}`);
    if(bad.length) mustFit.push(`${label} ${w}x${h}: unreachable=${bad.join(',')}`);
    console.log(`${label} ${w}x${h}: doc=${immediate.doc.join('x')} initial=${hidden.join(',')||'-'} unreachable=${bad.join(',')||'-'}`);
    if(shot){ await page.evaluate(()=>{window.scrollTo(0,0);document.querySelectorAll('.room-card,.card-inner > [data-screen],.game-main,.game-side,#portal-result').forEach(x=>{x.scrollTop=0;x.scrollLeft=0;});}); await page.screenshot({path:path.join(output,`${label}-${w}x${h}.png`),animations:'disabled'}); }
  }
  await page.setViewportSize(original);
}
async function main(){
  fs.mkdirSync(output,{recursive:true});
  const browser=await chromium.launch({...(process.env.CROCODILE_CHROMIUM_EXECUTABLE ? {executablePath:process.env.CROCODILE_CHROMIUM_EXECUTABLE} : {channel:process.env.CROCODILE_CHROMIUM_CHANNEL || 'msedge'}),headless:true});
  const members=[];
  async function add(id,n,mobile=false){
    const ctx=await browser.newContext({viewport:{width:1280,height:720},isMobile:mobile,hasTouch:mobile, reducedMotion:'reduce'});
    await ctx.route('**/*',route=>new URL(route.request().url()).hostname==='127.0.0.1'?route.continue():route.abort());
    const p=await ctx.newPage(); p.setDefaultTimeout(10000);p.on('pageerror',err=>errors.push(err.message));
    await p.goto(base+(id?'/start?sessionId='+id:''));
    if(id) await p.waitForFunction(()=>document.querySelector('#name-hint').textContent!=='До 32 символов');
    if(n) await p.locator('#player-name').fill(n);
    members.push({ctx,p});return p;
  }
  async function choose(artist){
    const opt=artist.locator('#word-options .word-option').first(); await opt.waitFor();const word=(await opt.innerText()).trim(); await opt.click();return word;
  }
  async function guess(p,word){ const input=p.locator('#guess-input'); await p.waitForFunction(()=>!document.querySelector('#guess-input').disabled&&!document.querySelector('#guess-panel').hidden); await input.fill(word);await input.press('Enter'); }
  async function join(p,code){await p.locator('#open-join').click();await p.locator('#room-code-input').fill(code);await p.locator('#join-submit').click();await p.locator('#screen-lobby').waitFor();}
  try{
    const a=await add('alice',null), b=await add('bob',null), g=await add('guest','Гость самой длинной фамилии',true);
    await snapshot(g,'home',['#player-name','#open-create','#open-join','#open-rules']);
    await a.locator('#open-create').click();await a.waitForFunction(()=>!document.querySelector('#create-submit').disabled);
    await snapshot(a,'create',['#screen-create [data-back]','#topic-cards label:first-child','#create-submit']);
    await a.locator('#create-submit').click();await a.locator('#screen-lobby').waitFor();const code=(await a.locator('#lobby-code').innerText()).trim();
    await b.locator('#open-join').click();await snapshot(b,'join',['#screen-join [data-back]','#room-code-input','#join-submit']);
    await b.locator('#room-code-input').fill(code);await b.locator('#join-submit').click();await b.locator('#screen-lobby').waitFor();
    await join(g,code);
    for(let i=0;i<5;i++){const p=await add(null,`${i} ${'Ж'.repeat(30)}`,i%2===0);await join(p,code);}
    await a.waitForFunction(()=>document.querySelectorAll('#player-list li').length===8);
    await snapshot(a,'lobby8',['#copy-code','#player-list','#start-game','#leave-room'],['#player-list li:first-child','#player-list li:last-child','#copy-code','#start-game','#leave-room']);
    await a.locator('#start-game').click();
    await a.locator('#word-options .word-option').first().waitFor();
    await snapshot(a,'choose-artist',['#timer','#word-options > .word-option:first-child, #word-options > .artist-option-card:first-child .word-option','#word-options > .word-option:last-child, #word-options > .artist-option-card:last-child .word-option','#leave-game']);
    await snapshot(g,'choose-guesser',['#timer','#guess-input','#guess-submit','#leave-game']);
    const first=await choose(a);
    // On the integrated drawing build (not the baseline placeholder), verify the
    // real artist controls and board. Never synthesize drawing DOM to pass QA.
    if(await a.locator('[data-croc-canvas]').count()){
      await a.locator('[data-tools]').waitFor();
      await snapshot(a,'drawing-artist',['#timer','#word-current','[data-paper]','#leave-game'],['[data-paper]','[data-tool="brush"]','[data-tool="eraser"]','[data-color]:first-child','[data-color]:last-child','[data-width]:first-child','[data-width]:last-child','[data-clear]','#leave-game']);
      await snapshot(g,'drawing-observer',['#timer','#guess-input','#guess-submit','[data-paper]','#leave-game'],['[data-paper]','#guess-input','#guess-submit','#leave-game']);
      const original=a.viewportSize();
      for(const [w,h] of sizes){
        await a.setViewportSize({width:w,height:h});
        for(const sel of ['[data-tool="eraser"]','[data-tool="brush"]','[data-color]:last-child','[data-width]:last-child','[data-clear]','[data-cancel]']){
          await a.locator(sel).click();
          assert.deepEqual(await a.evaluate(()=>[scrollX,scrollY]),[0,0],`drawing control ${sel} ${w}x${h}: page moved`);
          const wordVisible=await a.locator('#word-current').evaluate(el=>{const r=el.getBoundingClientRect();return el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));});
          assert.ok(wordVisible,`current artist word hidden after ${sel} ${w}x${h}`);
        }
        const board=a.locator('[data-paper]');await board.scrollIntoViewIfNeeded();
        const rect=await board.boundingBox();
        assert.ok(rect && Math.abs(rect.width/rect.height-4/3)<0.02,`drawing board aspect ${w}x${h}`);
        assert.deepEqual(await a.evaluate(()=>[scrollX,scrollY]),[0,0],`drawing board ${w}x${h}: page moved`);
        findings.push({label:'drawing-controls-real-clicks',w,h,board:[rect.width,rect.height],ratio:rect.width/rect.height});
      }
      await a.setViewportSize(original);
    }
    for(let rep=0;rep<3;rep++){
      for(const {p} of members.slice(1)) await guess(p,`wrong-${rep}-${members.indexOf(members.find(m=>m.p===p))}-${'z'.repeat(40)}`);
      await b.waitForTimeout(300);
    }
    await g.waitForFunction(()=>document.querySelectorAll('#chat-log li').length>=12);
    await snapshot(g,'long-chat-guesser',['#timer','#guess-input','#guess-submit','#leave-game'],['#guess-input','#guess-submit','#score-list li:first-child','#score-list li:last-child','#chat-log li:first-child','#chat-log li:last-child','#leave-game']);
    await snapshot(a,'long-chat-artist',['#timer','#word-current','#leave-game'],['#word-current','#score-list li:last-child','#chat-log li:last-child','#leave-game']);
    for(const {p} of members.slice(1)) await guess(p,first);
    // Continue an actual 8-player game. Every participant becomes the artist once.
    for(let i=1;i<members.length;i++){
      const artist=members[i].p; const word=await choose(artist);
      for(let j=0;j<members.length;j++) if(j!==i) await guess(members[j].p,word);
    }
    await g.locator('#screen-results').waitFor();await g.locator('#portal-login-form').waitFor();
    await snapshot(a,'results8-host',['#rematch','#leave-results'],['#results-list li:first-child','#results-list li:last-child','#rematch','#leave-results']);
    await snapshot(g,'guest-results-login',['#leave-results','#portal-result-title'],['#results-list li:first-child','#results-list li:last-child','#leave-results','#portal-login','#portal-password','#portal-login-submit']);
    await a.locator('#rematch').click();await g.locator('#screen-game').waitFor();
    await snapshot(g,'rematch-pending-receipt',['#timer','#leave-game','#portal-result-title'],['#guess-input','#guess-submit','#leave-game','#portal-login-submit']);
    await g.locator('#leave-game').click();await g.locator('#screen-home').waitFor();
    await snapshot(g,'home-pending-login',['#player-name','#open-create','#open-join','#open-rules','#portal-result-title'],['#player-name','#open-create','#open-join','#open-rules','#portal-login','#portal-password','#portal-login-submit']);
    await g.locator('#open-create').click();await g.waitForFunction(()=>!document.querySelector('#create-submit').disabled);await g.locator('#create-submit').click();await g.locator('#screen-lobby').waitFor();
    const newCode=(await g.locator('#lobby-code').innerText()).trim();
    for(const {p} of members.filter(m=>m.p!==g)){
      const leave=p.locator('#leave-game:visible,#leave-results:visible,#leave-room:visible').first();
      if(await leave.count()) await leave.click();await p.locator('#screen-home').waitFor();await join(p,newCode);
    }
    await g.locator('#portal-login-form').waitFor();await g.waitForFunction(()=>document.querySelectorAll('#player-list li').length===8);
    await snapshot(g,'lobby8-pending-login',['#copy-code','#player-list','#leave-room','#portal-result-title'],['#player-list li:first-child','#player-list li:last-child','#copy-code','#leave-room','#portal-login','#portal-password','#portal-login-submit']);
    await g.setViewportSize({width:568,height:320});
    await g.locator('#portal-login').fill('guest_login');await g.locator('#portal-password').fill('good');await g.keyboard.press('Tab');
    await g.waitForFunction(()=>document.activeElement.id==='portal-login-submit');
    const kb=await g.locator('#portal-login-submit').evaluate(el=>{const r=el.getBoundingClientRect();return {hit:el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)),scroll:[scrollX,scrollY]};});
    findings.push({label:'keyboard-landscape',...kb});
    if(!kb.hit||kb.scroll.some(n=>Math.abs(n)>1)) mustFit.push(`keyboard-landscape ${JSON.stringify(kb)}`);
    await g.keyboard.press('Enter');await g.waitForFunction(()=>document.querySelector('#portal-login-form').hidden);
    assert.deepEqual(errors,[],'JS errors');
    console.log(`COMPLETE ${findings.length} state/viewport checks (${mustFit.length} failures, ${unreachable.length} initially hidden groups), ${browser.version()}`);
    if(strict) assert.deepEqual(mustFit,[],'Layout failures');
  }finally{fs.writeFileSync(path.join(output,'measurements.json'),JSON.stringify({findings,mustFit,unreachable,errors},null,2));await browser.close();}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
