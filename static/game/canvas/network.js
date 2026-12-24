/* Socket adapter for authoritative round-scoped Canvas state. */
(() => {
  "use strict";
  function create({widget, getSocket, notify}) {
    let roundId = null, revision = 0, writable = false, drawing = false;
    let syncing = false, clearing = false, generation = 0, requestAt = -Infinity;
    let retryTimer = null, responseTimer = null, requested = false;
    const queued = new Map();
    function stopRequests() {
      clearTimeout(retryTimer); clearTimeout(responseTimer);
      retryTimer = responseTimer = null; requested = false;
    }
    function refresh() {
      widget.setDrawingEnabled(Boolean(roundId && writable && !syncing && !clearing));
      widget.setStatus(!roundId ? "Ожидаем начала раунда." :
        syncing ? "Восстанавливаем рисунок…" :
        drawing ? writable ? "Рисуй на поле." : "Рисует художник." :
        "Ожидаем выбора слова.");
    }
    function context({id, canDraw, active, isOnline, actor}) {
      if (id !== roundId) {
        roundId = id || null; generation++; revision = 0; syncing = clearing = false;
        queued.clear(); stopRequests(); widget.setRound(roundId);
      }
      drawing = Boolean(active);
      writable = Boolean(id && canDraw);
      // The room may continue while offline. Never enable gestures until restored.
      if (!isOnline && id) {
        stopRequests(); syncing = true;
      }
      refresh();
    }
    function current(data) {
      return !!roundId && data?.roundId === roundId &&
        Number.isSafeInteger(data.revision) && data.revision >= 0;
    }
    function ask() {
      if (!roundId || !getSocket()?.connected || requested) return;
      const wait = 1050 - (performance.now() - requestAt);
      if (wait > 0) {
        if (retryTimer === null) retryTimer = setTimeout(() => {retryTimer = null; ask()}, wait);
        return;
      }
      const token = generation, id = roundId;
      requested = true; requestAt = performance.now();
      getSocket().timeout(4000).emit("request_canvas_state", {roundId:id}, (err, ack) => {
        if (token !== generation || !requested) return;
        if (err || !ack?.ok) {
          clearTimeout(responseTimer); responseTimer = null; requested = false;
          if (getSocket()?.connected) ask();
        }
      });
      // If the event (normally before its ACK) was lost, retry the read only.
      responseTimer = setTimeout(() => {
        if (token !== generation || !requested) return;
        requested = false; ask();
      }, 4500);
    }
    function repair(reason) {
      syncing = true; clearing = false; refresh();
      if (reason) notify(reason);
      ask();
    }
    function apply(event, payload) {
      if (event === "stroke") widget.applyStroke(payload);
      else widget.clear();
      revision = payload.revision;
    }
    function drain() {
      for (const n of queued.keys()) if (n <= revision) queued.delete(n);
      while (queued.has(revision+1)) {
        const next = queued.get(revision+1); queued.delete(revision+1);
        apply(next.event,next.payload);
      }
      if (queued.size) repair();
    }
    function receive(event,payload,artist) {
      if (!current(payload) || payload.revision <= revision) return;
      // Local artist packets are painted optimistically by the component.
      // clear_canvas is broadcast to everyone; ACK/event can arrive in either order.
      if (artist && !syncing) {
        revision = payload.revision;
        return;
      }
      if (!syncing && payload.revision === revision+1) {
        apply(event,payload); drain();
      } else {
        if (queued.size < 128) queued.set(payload.revision,{event,payload});
        repair();
      }
    }
    function restore(s) {
      if (!current(s) || !Array.isArray(s.strokes) || s.revision < revision) return false;
      stopRequests(); widget.restoreDrawing(s.strokes);
      revision = s.revision; clearing = syncing = false;
      drain(); refresh(); return true;
    }
    function send(event,payload) {
      const sock = getSocket();
      if (!roundId || !writable || syncing || clearing || !sock?.connected) {
        // A gesture could finish just as the authoritative phase changes.
        if (roundId && sock?.connected && writable) repair();
        return;
      }
      const token = generation, id = roundId;
      if (event === "clear_canvas") {clearing = true; refresh();}
      sock.timeout(5000).emit(event,{...payload,roundId:id},(err,ack) => {
        if (token !== generation || id !== roundId) return;
        if (err || !ack?.ok || ack.roundId !== id || !Number.isSafeInteger(ack.revision)) {
          repair(ack?.message || "Не удалось передать рисунок; восстанавливаем поле.");
          return;
        }
        revision = Math.max(revision,ack.revision);
        if (event === "clear_canvas") {clearing = false; refresh();}
      });
    }
    return Object.freeze({context,restore,receive,repair,send,
      reset:() => context({id:null}), suspend:() => context({id:roundId,active:drawing,isOnline:false}),
    });
  }
  window.CrocCanvasNetwork = Object.freeze({create});
})();
