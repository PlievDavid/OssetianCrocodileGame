/* The component owns pixels and gestures, not sockets, permissions or round timing. */
(() => {
  "use strict";
  const COLORS = [
    ["#000000","Чёрный"], ["#FFFFFF","Белый"], ["#72777C","Серый"], ["#D63843","Красный"],
    ["#EC7928","Оранжевый"], ["#F5CF32","Жёлтый"], ["#25824D","Зелёный"], ["#52BDDB","Голубой"],
    ["#2759BF","Синий"], ["#7948A8","Фиолетовый"], ["#EB7FAA","Розовый"], ["#865537","Коричневый"],
  ];
  const WIDTHS = [[.003,"Очень тонкая",2],[.006,"Тонкая",4],[.012,"Средняя",8],[.024,"Толстая",14],[.04,"Очень толстая",22]];
  const MAX_POINTS = 32, PACKET_MS = 45;
  const unit = n => Number.isFinite(n) && n >= 0 && n <= 1;
  const same = (a,b) => a.x === b.x && a.y === b.y;
  function copyPacket(s) {
    if (!s || !["brush","eraser"].includes(s.tool) || typeof s.color !== "string" ||
        !/^#[0-9a-f]{6}$/i.test(s.color) || !Number.isFinite(s.width) || s.width < .001 || s.width > .1 ||
        typeof s.strokeId !== "string" || !Number.isSafeInteger(s.sequence) || s.sequence < 0 ||
        !Array.isArray(s.points) || !s.points.length || s.points.length > 64 ||
        !s.points.every(p => p && unit(p.x) && unit(p.y))) return null;
    return {strokeId:s.strokeId, sequence:s.sequence, tool:s.tool, color:s.color, width:s.width,
      points:s.points.map(p => ({x:p.x,y:p.y}))};
  }

  function create({root,onStroke=()=>{},onClear=()=>{}}) {
    const $ = s => root.querySelector(s);
    const paper = $("[data-paper]"), ctx = paper.getContext("2d",{alpha:false}), tools = $("[data-tools]");
    const confirmBox = $("[data-confirm-box]"), clearButton = $("[data-clear]");
    const listeners = new AbortController(), listen = (el,k,fn) => el.addEventListener(k,fn,{signal:listeners.signal});
    let strokeTool = "brush", color = COLORS[0][0], width = WIDTHS[2][0];
    let round = null, enabled = false, dead = false, gesture = null, timer = null, history = [];
    let inkAreaInitialized = false;

    function addChoice(parent, key, value, label, mark, css, styleValue) {
      const button = document.createElement("button"), sample = document.createElement("span");
      button.type = "button"; button.dataset[key] = value;
      button.setAttribute("aria-label",label); button.title = label;
      sample.className = mark; sample.style.setProperty(css,styleValue); sample.setAttribute("aria-hidden","true");
      button.append(sample); parent.append(button);
    }
    COLORS.forEach(([hex,label]) => addChoice($("[data-colors]"),"color",hex,label,"croc-canvas__swatch","--swatch",hex));
    WIDTHS.forEach(([n,label,px]) => addChoice($("[data-widths]"),"width",n,label,"croc-canvas__sample","--sample",px+"px"));
    function refresh() {
      tools.querySelectorAll("[data-tool],[data-color],[data-width]").forEach(b => {
        const {tool:t,color:c,width:w} = b.dataset;
        b.setAttribute("aria-pressed",String(t ? t === strokeTool : c ? c === color : Number(w) === width));
      });
    }
    function setTool(t) { if (t === "brush" || t === "eraser") { strokeTool=t; refresh(); } }
    function setColor(c) {
      if (typeof c !== "string" || !COLORS.some(([v])=>v===c.toUpperCase())) return;
      color=c.toUpperCase(); strokeTool="brush"; refresh();
    }
    function setBrushSize(w) { if (WIDTHS.some(([n])=>n===Number(w))) { width=Number(w); refresh(); } }

    // Use backing pixels on both axes; width is always a fraction of paper width.
    function paint(s, a, b) {
      const w=paper.width, h=paper.height, weight=s.width*w;
      const ink=s.tool === "eraser" ? "#FFFFFF" : s.color;
      ctx.beginPath();
      if (!b) { ctx.fillStyle=ink; ctx.arc(a.x*w,a.y*h,weight/2,0,Math.PI*2); ctx.fill(); }
      else { ctx.strokeStyle=ink; ctx.lineWidth=weight; ctx.lineCap="round"; ctx.moveTo(a.x*w,a.y*h); ctx.lineTo(b.x*w,b.y*h); ctx.stroke(); }
    }
    function paintPacket(s) {
      if (s.sequence === 0) paint(s,s.points[0]);
      for (let i=1;i<s.points.length;i++) paint(s,s.points[i-1],s.points[i]);
    }
    function repaint() {
      ctx.fillStyle="#FFFFFF"; ctx.fillRect(0,0,paper.width,paper.height);
      history.forEach(paintPacket);
      if (gesture) paintPacket(gesture.packet);
    }
    function resize() {
      if (dead) return;
      const r=paper.getBoundingClientRect();
      if (!r.width || !r.height) return; // hidden screen: keep its logical history
      const dpr=window.devicePixelRatio || 1, w=Math.round(r.width*dpr), h=Math.round(r.height*dpr);
      if (inkAreaInitialized && w===paper.width && h===paper.height) return;
      paper.width=Math.max(1,w); paper.height=Math.max(1,h); inkAreaInitialized=true; repaint();
    }
    function stopTimer() { if (timer!==null) { clearTimeout(timer); timer=null; } }
    function dropGesture() {
      if (!gesture) return;
      const id=gesture.pointer; gesture=null; stopTimer();
      if (paper.hasPointerCapture(id)) paper.releasePointerCapture(id);
    }
    function clear() { dropGesture(); stopTimer(); history=[]; confirmBox.hidden=true; repaint(); }
    function restoreDrawing(strokes) {
      if (!Array.isArray(strokes)) return;
      dropGesture(); history=strokes.map(copyPacket).filter(Boolean); repaint();
    }
    function applyStroke(stroke) {
      const s=copyPacket(stroke); if (!s || dead) return;
      history.push(s); paintPacket(s);
    }
    function setDrawingEnabled(value) {
      enabled=Boolean(value) && !dead;
      if (!enabled) {
        // A phase change is authoritative: discard only the unacknowledged local tail.
        if (gesture) { dropGesture(); repaint(); }
        confirmBox.hidden=true;
      }
      tools.hidden=!enabled; root.toggleAttribute("data-drawing",enabled);
    }
    function setRound(id) { if (id!==round) { round=id; clear(); } }
    function setStatus(text) { $("[data-canvas-status]").textContent=text || ""; }
    function point(e,rect) {
      const norm=n=> Math.round(Math.max(0,Math.min(1,n))*100000)/100000;
      return {x:norm((e.clientX-rect.left)/rect.width),y:norm((e.clientY-rect.top)/rect.height)};
    }
    function inkPoint(p) {
      const s=gesture.packet, last=s.points[s.points.length-1];
      if (!same(last,p)) { s.points.push(p); paint(s,last,p); }
    }
    function sample(p) {
      const s=gesture.packet;
      // Leave one slot for the newest endpoint on unusually high-rate pen hardware.
      if (s.points.length < MAX_POINTS-1) inkPoint(p); else gesture.latest=p;
    }
    function flush() {
      stopTimer(); if (!gesture) return;
      if (gesture.latest) { inkPoint(gesture.latest); gesture.latest=null; }
      const s=gesture.packet;
      if (s.sequence!==0 && s.points.length===1) return;
      history.push(s);
      gesture.packet={...s,sequence:s.sequence+1,points:[s.points[s.points.length-1]]};
      onStroke(copyPacket(s));
    }
    function armTimer() { if (timer===null) timer=setTimeout(flush,PACKET_MS); }
    function start(e) {
      if (dead || !enabled || gesture || e.button!==0 || !e.isPrimary) return;
      resize(); const r=paper.getBoundingClientRect(); if (!r.width || !r.height) return;
      const p=point(e,r), bytes=crypto.getRandomValues(new Uint8Array(12));
      const id="p"+Array.from(bytes,b=>b.toString(16).padStart(2,"0")).join("");
      gesture={pointer:e.pointerId,latest:null,packet:{strokeId:id,sequence:0,tool:strokeTool,
        color:strokeTool==="eraser"?"#FFFFFF":color,width,points:[p]}};
      paper.setPointerCapture(e.pointerId); paint(gesture.packet,p); armTimer(); e.preventDefault();
    }
    function move(e) {
      if (!gesture || gesture.pointer!==e.pointerId) return;
      const r=paper.getBoundingClientRect(); if (!r.width || !r.height) return;
      // getCoalescedEvents is optional (notably on LAN HTTP).
      const events=e.getCoalescedEvents?.() || [];
      for (const ce of events) sample(point(ce,r));
      sample(point(e,r)); armTimer(); e.preventDefault();
    }
    function finish(e) {
      if (!gesture || gesture.pointer!==e.pointerId) return;
      // pointercancel/lostcapture can carry default coordinates: keep only observed samples.
      if (e.type==="pointerup") move(e);
      flush(); dropGesture();
    }
    function cancelConfirm() { confirmBox.hidden=true; clearButton.focus({preventScroll:true}); }
    listen(tools,"click",e=>{
      const b=e.target.closest("button"); if (!enabled || !b || !tools.contains(b)) return;
      if (b===clearButton) { confirmBox.hidden=false; $("[data-cancel]").focus({preventScroll:true}); }
      else if (b.hasAttribute("data-cancel")) cancelConfirm();
      else if (b.hasAttribute("data-confirm")) { clear(); onClear(); clearButton.focus({preventScroll:true}); }
      else if (b.dataset.tool) setTool(b.dataset.tool);
      else if (b.dataset.color) setColor(b.dataset.color);
      else if (b.dataset.width) setBrushSize(b.dataset.width);
    });
    listen(tools,"keydown",e=>{ if (e.key==="Escape" && !confirmBox.hidden) { e.preventDefault(); cancelConfirm(); } });
    listen(paper,"pointerdown",start); listen(paper,"pointermove",move);
    ["pointerup","pointercancel","lostpointercapture"].forEach(k=>listen(paper,k,finish));
    const observer=new ResizeObserver(resize); observer.observe(paper);
    listen(window,"resize",resize);
    function destroy() {
      if (dead) return;
      setDrawingEnabled(false); dead=true; observer.disconnect(); listeners.abort(); history=[];
      $("[data-colors]").replaceChildren(); $("[data-widths]").replaceChildren();
    }
    refresh(); setDrawingEnabled(false); resize();
    return Object.freeze({setDrawingEnabled,setTool,setColor,setBrushSize,setStatus,setRound,clear,applyStroke,restoreDrawing,resize,destroy});
  }
  window.CrocCanvas=Object.freeze({create});
})();
