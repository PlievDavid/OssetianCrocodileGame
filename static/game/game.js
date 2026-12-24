(() => {
  "use strict";
  const msg = window.CROC_MESSAGES;
  const byId = (id) => document.getElementById(id);
  const screens = [...document.querySelectorAll("[data-screen]")];
  const table = byId("table"), nameField = byId("player-name"), codeField = byId("room-code-input");
  const notice = byId("notice"), rules = byId("rules");
  const tokenKey = "rudz.game.crocodile.name.v1";
  const colors = ["#c3dabc","#f3dba2","#dccce9","#c0dce2","#f0c7b3","#c7d7a0"];
  const topicsUrl = document.body.dataset.topicsUrl || "/api/topics";
  let screen = "home", socket = null, online = false;
  let playerId = null, room = null, pending = null;
  const resumeKey = "rudz.game.crocodile.resume.v1";
  let resume = null, recovery = null, deferredToken = null;
  try { resume = JSON.parse(sessionStorage.getItem(resumeKey) || "null"); } catch {}
  if (!resume || !/^[A-Z]{4}$/.test(resume.code || "") ||
      typeof resume.resumeToken !== "string" || !resume.resumeToken || resume.resumeToken.length > 256) resume = null;
  function saveResume(value) {
    resume = value;
    try {
      if (value) sessionStorage.setItem(resumeKey, JSON.stringify(value));
      else sessionStorage.removeItem(resumeKey);
    } catch { /* Reconnect still works in this tab without storage. */ }
  }
  const canvas = window.CrocCanvas.create({
    root: document.querySelector("[data-croc-canvas]"),
    onStroke: packet => canvasNet.send("stroke", packet),
    onClear: () => canvasNet.send("clear_canvas", {}),
  });
  const canvasNet = window.CrocCanvasNetwork.create({widget:canvas, getSocket:()=>socket, notify:say});
  let topics = null, fetching = null, selectedTopic = null, bannerKind = "";
  let round = null, wordOptions = null, chosenWord = null, selfGuessedRound = null;
  let hintsLeft = 3, hints = [], guessFeedback = "";
  let chatMessages = [], gameOver = null, phaseClock = null;
  const portalHistory = new Map();
  let lastSavedResult = null;
  let portalProfile = null, portalResultState = null, portalLoginError = "";

  function icon(name) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg"), use = document.createElementNS(ns, "use");
    svg.setAttribute("class", "icon"); svg.setAttribute("aria-hidden", "true");
    use.setAttribute("href", document.body.dataset.icons + "#" + name);
    svg.append(use); return svg;
  }
  function say(message = "", kind = "") {
    notice.textContent = message; notice.hidden = !message; bannerKind = kind;
  }
  function show(next, focus = true) {
    screen = next; table.dataset.view = next;
    screens.forEach((panel) => { panel.hidden = panel.dataset.screen !== next; });
    if (focus) {
      const target = next === "join" ? codeField : byId(next + "-title");
      target?.focus({preventScroll:true});
      const rect = target?.getBoundingClientRect();
      if (rect && (rect.top < 4 || rect.bottom > window.innerHeight - 4)) {
        target.scrollIntoView({block:"nearest"});
      }
    }
    syncButtons();
    updateTimer();
    renderPortalResult();
  }
  function currentRoundId() { return round?.roundId || room?.roundId || null; }
  function currentPhase() { return room?.status === "playing" ? (room.phase || round?.phase || null) : null; }
  function isArtist() { return Boolean(room && playerId && room.artistId === playerId); }
  function syncButtons() {
    const locked = Boolean(pending || recovery);
    byId("create-submit").disabled = !online || locked || !selectedTopic || screen !== "create";
    byId("join-submit").disabled = !online || locked;
    document.querySelectorAll("[data-leave]").forEach((b) => { b.disabled = !online || locked; });
    document.querySelectorAll("[data-back]").forEach((b) => { b.disabled = locked; });
    byId("topics").disabled = locked;
    const status = byId("action-status");
    if (status) {
      status.hidden = !locked;
      status.textContent = msg.busy?.[pending?.event] || "";
    }
    document.querySelector(".room-card").setAttribute("aria-busy", String(locked));

    const start = byId("start-game");
    start.hidden = !room || room.hostId !== playerId || screen !== "lobby";
    start.disabled = !online || locked || !room || room.players.length < 3
      || room.status !== "lobby" || screen !== "lobby";

    const rematch = byId("rematch");
    if (rematch) {
      rematch.hidden = !room || room.hostId !== playerId;
      rematch.disabled = !online || locked || !room || room.players.length < 3;
    }

    const phase = currentPhase();
    const open = !phaseExpired();
    const canType = Boolean(online && open && room?.status === "playing"
      && phase === "guessing" && !isArtist() && selfGuessedRound !== currentRoundId());
    const guessInput = byId("guess-input");
    // Disabling a focused input blurs it and dismisses a phone's keyboard.
    // While an ACK is pending keep typing available, but don't submit twice.
    if (guessInput) guessInput.disabled = !canType;
    byId("guess-submit").disabled = !canType || locked || !guessInput?.value.trim();
    byId("request-hint").disabled = !canType || locked || hintsLeft <= 0;
    document.querySelectorAll("#word-options button").forEach((b) => {
      b.disabled = !online || locked || !open || phase !== "choosing";
    });
    byId("portal-login-submit").disabled = !online || locked;
    byId("retry-result").disabled = !online || locked;
    canvasNet.context({
      id: room?.status === "playing" && screen === "game" ? currentRoundId() : null,
      active: phase === "guessing", canDraw: Boolean(online && !recovery && open && isArtist() && phase === "guessing" && chosenWord),
      isOnline: online && !recovery, actor:isArtist(),
    });
  }
  function setConnection(status, label) {
    online = status === "online";
    byId("connection").classList.toggle("online", online);
    byId("connection").querySelector("span").textContent = label;
    syncButtons();
  }
  const portalKey = "rudz.game.crocodile.portal.v1";
  let portalTicket = document.body.dataset.portalTicket || "";
  if (portalTicket) {
    // A genuinely new portal launch must not adopt a previous room's token.
    saveResume(null);
    // Replace the portal query string, but retain the launch across a refresh of this tab.
    try { sessionStorage.setItem(portalKey, portalTicket); } catch { /* still works until reload */ }
    history.replaceState(null, "", document.body.dataset.gameHome);
    delete document.body.dataset.portalTicket;
  } else {
    try { portalTicket = sessionStorage.getItem(portalKey) || ""; } catch { /* ordinary guest */ }
  }
  function showPortal(profile) {
    portalProfile = profile;
    const hint = byId("name-hint");
    const wasPortalName = nameField.readOnly;
    nameField.readOnly = profile.state === "player";
    if (nameField.readOnly) {
      nameField.value = [...profile.name].slice(0, 32).join("");
      nameField.title = profile.name;
      hint.textContent = "Баллы на Рудзынге: " + profile.points;
    } else {
      if (wasPortalName) nameField.value = "";
      nameField.removeAttribute("title");
      hint.textContent = profile.state === "guest" ? "Гость · без рейтинга"
        : profile.state === "expired" ? "Сессия истекла. Для рейтинга войди через портал."
        : "Портал недоступен. Можно играть без рейтинга.";
    }
    renderPortalResult();
  }
  function setPortalLoginError(text = "") {
    portalLoginError = text || "";
    const el = byId("portal-login-error");
    if (el) { el.textContent = portalLoginError; el.hidden = !portalLoginError; }
  }
  function renderPortalResult() {
    const box = byId("portal-result"); if (!box) return;
    const finalScreen = screen === "results" && Boolean(gameOver);
    const open = [...portalHistory.values()].filter(r =>
      (r.state !== "saved" && (r.canLogin !== false || r.state !== "login_required")) ||
      (finalScreen && r.matchId === gameOver.matchId));
    if (!finalScreen && lastSavedResult && !open.some(r => r.resultId === lastSavedResult.resultId)) open.push(lastSavedResult);
    const selected = open.find(r => r.resultId === portalResultState?.resultId) ||
      open.find(r => r.matchId === gameOver?.matchId) || open[0];
    portalResultState = selected || null;
    box.hidden = !finalScreen && !selected;
    if (box.hidden) return;
    const history = byId("portal-history");
    byId("portal-history-label").hidden = open.length < 2;
    history.replaceChildren(...open.map(r => {
      const o = document.createElement("option"); o.value = r.resultId;
      o.textContent = "Матч " + r.matchId.slice(0, 8) + " · " + r.totalPoints + " балл(ов)";
      o.selected = r === selected; return o;
    }));
    byId("portal-dismiss").hidden = !selected || selected !== lastSavedResult || finalScreen;
    const status = byId("portal-result-status");
    const form = byId("portal-login-form");
    const retry = byId("retry-result");
    status.textContent = ""; form.hidden = true; retry.hidden = true; retry.textContent = "Повторить отправку";
    const result = portalResultState;
    if (!result) {
      if (portalProfile?.state === "player") status.textContent = "Сохраняем результат на портале…";
      else if (portalProfile?.state === "guest") {
        status.textContent = "Войди в аккаунт Рудзынга, чтобы сохранить результат.";
        form.hidden = false;
      } else if (portalProfile?.state === "expired") status.textContent = "Сессия портала истекла. Результат не отправлен.";
      else if (portalProfile?.state === "error") status.textContent = "Портал был недоступен при запуске игры. Результат не отправлен.";
      else status.textContent = "Игра запущена вне портала — вход в рейтинг доступен только при запуске из Рудзынга.";
      return;
    }
    const total = result.totalPoints ?? 0;
    if (result.state === "saved") {
      status.textContent = total > 0
        ? "Результат сохранён на портале: " + total + " балл(ов) за " + (result.resultsCount || 0) + " раунд(ов)."
        : "Матч завершён. Начисленных баллов нет.";
    } else if (result.state === "login_required") {
      if (result.canLogin) {
        status.textContent = "Войди в аккаунт Рудзынга, чтобы сохранить " + total + " балл(ов) за матч.";
        form.hidden = false;
      } else {
        status.textContent = "Игра запущена вне портала — вход в рейтинг доступен только при запуске из Рудзынга.";
      }
    } else if (result.state === "unconfirmed") {
      status.textContent = result.message + " Матч: " + result.matchId +
        ". Для сверки у администратора: " + result.unconfirmed + ".";
      retry.textContent = "Отправить только неотправленные баллы";
      retry.hidden = !result.canRetry;
    } else if (result.state === "error") {
      status.textContent = result.message || "Не удалось сохранить результат на портале.";
      retry.hidden = false;
    }
    if (!form.hidden) setPortalLoginError(portalLoginError);
  }
  function rememberName() {
    if (nameField.readOnly) return;
    try { localStorage.setItem(tokenKey, nameField.value.trim()); } catch { /* Private browsing can disable storage. */ }
  }
  function validName() {
    const name = nameField.value.trim();
    if (!name || [...name].length > 32 || /[\u0000-\u001f\u007f]/.test(name)) {
      say(msg.invalidName); nameField.setAttribute("aria-invalid", "true"); nameField.focus(); return false;
    }
    nameField.value = name; nameField.removeAttribute("aria-invalid"); rememberName(); return true;
  }
  function selectTopic(id) {
    selectedTopic = id; syncButtons();
  }
  function renderTopics() {
    const cards = byId("topic-cards"); cards.replaceChildren();
    selectedTopic = topics.some((t) => t.id === selectedTopic) ? selectedTopic : topics[0]?.id || null;
    for (const topic of topics) {
      const label = document.createElement("label"); label.className = "topic-card";
      const art = document.createElement("span"); art.className = "topic-art";
      art.append(icon(topic.id === "animals" ? "paw" : topic.id === "objects" ? "cube" : "tag"));
      const name = document.createElement("strong"); name.textContent = topic.name;
      const radio = document.createElement("input"); radio.type = "radio"; radio.name = "topic";
      radio.value = topic.id; radio.checked = topic.id === selectedTopic;
      radio.addEventListener("change", () => { if (radio.checked) selectTopic(topic.id); });
      label.append(art, name, radio); cards.append(label);
    }
    byId("topic-info").textContent = topics.length ? "" : msg.empty;
    byId("topic-retry").hidden = topics.length > 0;
    syncButtons();
  }
  async function loadTopics() {
    if (topics?.length) { renderTopics(); return; }
    if (fetching) return fetching;
    byId("topic-info").textContent = msg.loading; byId("topic-retry").hidden = true;
    fetching = (async () => {
      try {
        const res = await fetch(topicsUrl, {headers:{Accept:"application/json"}});
        if (!res.ok) throw Error();
        const data = await res.json();
        if (!Array.isArray(data) || data.some((t) => !t || typeof t.id !== "string" || typeof t.name !== "string")) throw Error();
        topics = data; renderTopics();
        if (screen === "lobby") renderRoom();
      } catch {
        topics = null; selectedTopic = null; byId("topic-info").textContent = msg.topicsError;
        byId("topic-retry").hidden = false; syncButtons();
      } finally { fetching = null; }
    })();
    return fetching;
  }
  function avatarColor(key) {
    let h = 0;
    for (const c of key) h = (h * 31 + c.codePointAt(0)) >>> 0;
    return colors[h % colors.length];
  }
  function playerAvatar(person) {
    const avatar = document.createElement("span"); avatar.className = "avatar"; avatar.setAttribute("aria-hidden","true");
    avatar.style.setProperty("--avatar", avatarColor(person.id));
    avatar.textContent = [...person.name.trim()][0]?.toLocaleUpperCase() || "•";
    return avatar;
  }
  function renderRoom() {
    if (!room || !playerId) return;
    const players = room.players;
    byId("lobby-code").textContent = room.code;
    byId("lobby-topic").textContent = msg.theme + (topics?.find((t) => t.id === room.topic)?.name || room.topic);
    byId("player-count").textContent = players.length + " / " + room.maxPlayers;
    const list = byId("player-list"); list.replaceChildren();
    for (const person of players) {
      const row = document.createElement("li"); row.className = "player-row";
      const name = document.createElement("span"); name.className = "player-name"; name.textContent = person.name;
      row.append(playerAvatar(person), name);
      if (person.id === playerId) { const you = document.createElement("small"); you.className = "self-mark"; you.textContent = msg.you; row.append(you); }
      if (person.id === room.hostId) {
        const crown = document.createElement("span"); crown.className = "host-mark";
        crown.append(icon("crown"), document.createTextNode(msg.host)); row.append(crown);
      }
      list.append(row);
    }
    byId("lobby-wait").textContent = players.length < 3
      ? msg.fewer + " " + msg.notReady
      : (room.hostId === playerId ? msg.ready : msg.waitHost);
    syncButtons();
  }
  function sortedPlayers(players = room?.players || []) {
    return [...players].map((p, index) => ({p, index}))
      .sort((a, b) => b.p.score - a.p.score || a.index - b.index).map((x) => x.p);
  }
  function renderScoreList(element, winnerIds = null) {
    element.replaceChildren();
    for (const person of sortedPlayers(gameOver?.players && element.id === "results-list" ? gameOver.players : undefined)) {
      const row = document.createElement("li"); row.className = "score-row";
      if (winnerIds?.has(person.id)) row.classList.add("winner");
      const name = document.createElement("span"); name.className = "player-name"; name.textContent = person.name;
      const score = document.createElement("strong"); score.className = "score-value"; score.textContent = String(person.score);
      row.append(playerAvatar(person), name);
      if (person.id === playerId) { const you = document.createElement("small"); you.className = "self-mark"; you.textContent = msg.you; row.append(you); }
      if (person.id === room?.artistId && element.id === "score-list") { const mark = document.createElement("small"); mark.className = "artist-mark"; mark.textContent = "рисует"; row.append(mark); }
      if (winnerIds?.has(person.id)) { const mark = document.createElement("small"); mark.className = "winner-mark"; mark.textContent = "победитель"; row.append(mark); }
      row.append(score); element.append(row);
    }
  }
  function addChat(entry) {
    chatMessages.push(entry);
    if (chatMessages.length > 100) chatMessages.shift();
    renderChat();
  }
  function renderChat() {
    const log = byId("chat-log"); if (!log) return;
    log.replaceChildren();
    for (const entry of chatMessages) {
      const row = document.createElement("li");
      row.className = "chat-line " + (entry.kind || "system");
      if (entry.kind === "guess") {
        const who = document.createElement("strong"); who.textContent = entry.name + ": ";
        row.append(who, document.createTextNode(entry.text));
      } else {
        row.textContent = entry.text;
      }
      log.append(row);
    }
    log.scrollTop = log.scrollHeight;
  }
  function updateGuessFeedback(text) {
    guessFeedback = text || "";
    const el = byId("guess-feedback"); if (el) el.textContent = guessFeedback;
  }
  function renderHints() {
    byId("hints-left").textContent = String(hintsLeft);
    const list = byId("hint-list"); list.replaceChildren();
    for (const hint of hints) {
      const row = document.createElement("li"); row.className = "hint-item";
      const mark = document.createElement("b"); mark.textContent = hint.index + ".";
      row.append(mark, document.createTextNode(hint.text)); list.append(row);
    }
  }
  // Keep the focused option and its opened translation while room_state updates.
  let renderedWordOptions = null;
  function renderWordOptions(visible) {
    const box = byId("word-options");
    const source = visible && isArtist() ? wordOptions : null;
    if (renderedWordOptions === source) return;
    renderedWordOptions = source;
    box.replaceChildren();
    if (!source) return;

    function reveal(details) {
      for (const opened of box.querySelectorAll("details[open]")) {
        if (opened !== details) opened.open = false;
      }
    }

    for (const [index, option] of source.options.entries()) {
      const card = document.createElement("div"); card.className = "artist-option-card";
      const button = document.createElement("button"); button.type = "button"; button.className = "word-option";
      button.textContent = option.word;
      if (source.chosenId != null && String(source.chosenId) === String(option.id)) button.classList.add("chosen");

      const details = document.createElement("details"); details.className = "artist-translation";
      const summary = document.createElement("summary");
      summary.textContent = "Перевод"; summary.setAttribute("aria-label", "Перевод: " + option.word);
      const translation = document.createElement("p"); translation.className = "artist-translation-text";
      translation.id = "artist-translation-" + index;
      const translated = typeof option.translationRu === "string" ? option.translationRu.trim() : "";
      translation.textContent = translated || "Перевод не указан";
      button.setAttribute("aria-describedby", translation.id);
      details.append(summary, translation);

      const showTranslation = () => { reveal(details); details.open = true; };
      // Mouse and keyboard can inspect the option without performing its action.
      // Touch users open the independent native disclosure (summary), not the word.
      button.addEventListener("pointerenter", (event) => {
        if (event.pointerType === "mouse" || event.pointerType === "pen") showTranslation();
      });
      button.addEventListener("focus", showTranslation);
      summary.addEventListener("click", () => { if (!details.open) reveal(details); });
      button.addEventListener("click", () => chooseWord(option.id));
      card.append(button, details); box.append(card);
    }
  }
  function renderGame() {
    if (!room || !playerId || room.status !== "playing") {
      renderWordOptions(false);
      return;
    }
    const rid = room.roundId || round?.roundId;
    if (!round || (rid && round.roundId !== rid)) {
      round = {round: room.round, roundId: rid, artistId: room.artistId, phase: room.phase, endsAt: room.endsAt};
    } else {
      round = {...round, round: room.round, artistId: room.artistId, phase: room.phase, endsAt: room.endsAt};
    }
    const artist = room.players.find((p) => p.id === room.artistId);
    const artistIsMe = isArtist();
    const phase = room.phase || round.phase;
    const choosing = phase === "choosing";
    const hasOptions = Boolean(wordOptions && wordOptions.roundId === rid);
    const activeWord = chosenWord || (hasOptions && wordOptions.chosenId != null
      ? wordOptions.options.find((o) => String(o.id) === String(wordOptions.chosenId))?.word : null);
    byId("round-number").textContent = String(room.round);
    byId("artist-name").textContent = artist ? (artistIsMe ? "ты" : artist.name) : "…";
    byId("game-round-info").textContent = "Раунд " + room.round + " из " + room.players.length;
    byId("role-hint").textContent = choosing
      ? (artistIsMe ? "Выбери одно из трёх слов — остальные его не видят." : "Художник выбирает слово. Приготовься угадывать.")
      : (artistIsMe ? "Твоё слово ниже. Игроки пишут ответы в чате." : "Введи слово по-осетински. Можно взять до трёх подсказок.");

    const choicePanel = byId("choice-panel");
    choicePanel.hidden = !(artistIsMe && choosing && hasOptions && !chosenWord);
    renderWordOptions(!choicePanel.hidden);
    const current = byId("word-current");
    current.hidden = !(artistIsMe && (phase === "guessing" || activeWord));
    byId("artist-word").textContent = current.hidden ? "" : activeWord || "…";
    byId("choosing-wait").hidden = !(!artistIsMe && choosing);
    byId("guess-panel").hidden = artistIsMe;

    updateGuessFeedback(guessFeedback);
    renderHints();
    renderScoreList(byId("score-list"));
    renderChat();
    updateTimer();
    syncButtons();
  }
  function renderResults() {
    if (!gameOver) return;
    const winners = gameOver.winners || [];
    const winnerIds = new Set(winners.map((p) => p.id));
    const top = sortedPlayers(gameOver.players);
    byId("results-summary").textContent = winners.length > 1
      ? "Ничья: " + winners.map((p) => p.name).join(", ") + " — по " + (winners[0]?.score ?? 0) + " очк."
      : winners.length === 1
        ? "Победитель: " + winners[0].name + " — " + winners[0].score + " очк."
        : "Матч завершён.";
    renderScoreList(byId("results-list"), winnerIds);
    const host = room?.hostId === playerId;
    byId("rematch-hint").textContent = (room?.players.length || top.length) < 3
      ? "Для повторного матча нужно хотя бы трое игроков."
      : host ? "Новый матч начнётся с нулевого счёта." : "Повторный матч запускает хост.";
    renderPortalResult();
    syncButtons();
  }
  function observePhaseClock(payload) {
    if (!payload?.roundId || !payload.phase || !Number.isFinite(payload.endsAt)
        || !Number.isFinite(payload.serverNow)) {
      phaseClock = null; return;
    }
    const key = payload.roundId + ":" + payload.phase + ":" + payload.endsAt;
    const localEnd = performance.now() + Math.max(0, payload.endsAt - payload.serverNow);
    // A slower, later snapshot must not increase time on an unchanged phase.
    if (phaseClock?.key === key) phaseClock.localEnd = Math.min(phaseClock.localEnd, localEnd);
    else phaseClock = {key, roundId: payload.roundId, phase: payload.phase, localEnd, closed: false};
  }
  function phaseExpired() {
    return phaseClock?.roundId === currentRoundId() && phaseClock?.phase === currentPhase()
      && performance.now() >= phaseClock.localEnd;
  }
  function updateTimer() {
    const phase = currentPhase();
    const active = screen === "game" && room?.status === "playing" && phaseClock
      && phaseClock.roundId === currentRoundId() && phaseClock.phase === phase;
    const seconds = active ? Math.max(0, Math.ceil((phaseClock.localEnd - performance.now()) / 1000)) : 0;
    byId("timer-value").textContent = active ? String(seconds) : "--";
    byId("timer-label").textContent = phase === "choosing" ? "выбор слова" : phase === "guessing" ? "на ответ" : "секунд";
    byId("timer").classList.toggle("urgent", Boolean(active && seconds <= 10));
    if (active && !seconds && !phaseClock.closed) {
      phaseClock.closed = true; syncButtons();
    }
  }
  function resetGameState() {
    phaseClock = null; round = null; wordOptions = null; chosenWord = null; selfGuessedRound = null;
    canvasNet.reset(); byId("artist-word").textContent = ""; renderWordOptions(false);
    hintsLeft = 3; hints = []; guessFeedback = ""; chatMessages = []; gameOver = null;
    portalResultState = null; setPortalLoginError("");
    const input = byId("guess-input"); if (input) input.value = "";
    const password = byId("portal-password"); if (password) password.value = "";
    renderHints(); renderChat(); updateGuessFeedback("");
  }
  function clearPending() {
    if (pending) clearTimeout(pending.timer);
    pending = null; syncButtons();
  }
  function resetRoom() {
    // Clear identity before updating enabled controls; never revive a departed room.
    playerId = null; room = null; deferredToken = null; recovery = null; saveResume(null);
    clearPending(); byId("copy-status").textContent = "";
    resetGameState();
  }
  function enterIfReady() {
    if (!room || !playerId || !room.players.some((p) => p.id === playerId)) return;
    if (deferredToken) {saveResume({code:room.code,resumeToken:deferredToken}); deferredToken = null;}
    clearPending(); say();
    if (room.status === "playing") { show("game"); renderGame(); }
    else if (gameOver) { show("results"); renderResults(); }
    else { if (screen !== "lobby") show("lobby"); renderRoom(); }
  }
  function recoverTimeout(req) {
    if (pending !== req) return;
    // An ACK may have been lost after the mutation succeeded. Close this connection
    // so the server can release its room before a new attempt.
    resetRoom(); show("home"); socket.disconnect(); socket.connect(); say(msg.timeout);
  }
  function request(event, data) {
    if (pending) return;
    if (!online || !socket?.connected) { say(msg.offlineAction); return; }
    say();
    const req = {event}; pending = req; syncButtons();
    req.timer = setTimeout(() => recoverTimeout(req), 10000);
    const done = (ack) => {
      if (pending !== req) return;
      if (!ack?.ok) {
        clearPending();
        if (event !== "leave_room") { playerId = null; room = null; }
        say(ack?.message || msg.errors[ack?.code] || notice.textContent || msg.failure); return;
      }
      if (event === "leave_room") { resetRoom(); say(); show("home"); return; }
      if (typeof ack.playerId !== "string" || !ack.playerId) { recoverTimeout(req); return; }
      playerId = ack.playerId;
      if (typeof ack.resumeToken === "string" && ack.resumeToken) {
        const code = ack.code || room?.code || data?.code;
        if (typeof code === "string" && /^[A-Z]{4}$/.test(code)) saveResume({code,resumeToken:ack.resumeToken});
        else deferredToken = ack.resumeToken;
      }
      enterIfReady();
    };
    if (data === undefined) socket.emit(event, done);
    else socket.emit(event, data, done);
  }
  function command(event, data, done) {
    if (pending) return;
    if (!online || !socket?.connected) { say(msg.offlineAction); return; }
    say();
    const req = {event}; pending = req; syncButtons();
    req.timer = setTimeout(() => {
      if (pending !== req) return;
      clearPending(); say(msg.timeout);
    }, 10000);
    const finish = (ack) => {
      if (pending !== req) return;
      clearPending();
      if (!ack?.ok) {
        say(ack?.message || msg.errors?.[ack?.code] || msg.failure);
        if (typeof done === "function") done(ack);
        return;
      }
      say();
      if (typeof done === "function") done(ack);
    };
    if (data === undefined) socket.emit(event, finish);
    else socket.emit(event, data, finish);
  }
  function chooseWord(optionId) {
    if (!currentRoundId() || currentPhase() !== "choosing") return;
    command("choose_word", {roundId: currentRoundId(), optionId});
  }
  function restoreRoom() {
    if (!resume || !socket?.connected || recovery) return;
    const saved = resume, task = {events:[], overflow:false};
    recovery = task; setConnection("offline", msg.connecting);
    say("Восстанавливаем связь с комнатой…", "network");
    socket.timeout(8000).emit("resume_room", saved, (err, ack) => {
      if (recovery !== task) return;
      if (err || task.overflow) {
        // The ACK may have been lost. The stable room grant permits another
        // attempt without creating a duplicate participant.
        recovery = null;
        if (socket.connected) {socket.disconnect(); socket.connect();}
        return;
      }
      if (!ack?.ok || !ack.room || ack.room.code !== saved.code ||
          typeof ack.playerId !== "string" || !ack.room.players?.some(p=>p.id === ack.playerId)) {
        resetRoom(); setConnection("online", msg.online); show("home");
        say(ack?.message || "Не удалось восстановить комнату. Войди заново.");
        return;
      }
      playerId = ack.playerId;
      const snapshot = ack.room;
      room = null; resetGameState();
      room = snapshot; gameOver = null;
      saveResume({code:room.code,resumeToken:ack.resumeToken || saved.resumeToken});
      observePhaseClock(room);
      if (room.status === "playing") {
        round = {round:room.round, roundId:room.roundId, artistId:room.artistId, phase:room.phase, endsAt:room.endsAt};
        if (isArtist()) {
          wordOptions = ack.wordOptions?.roundId === room.roundId ? ack.wordOptions : null;
          chosenWord = ack.chosenWord?.roundId === room.roundId ? ack.chosenWord.word : null;
        } else {
          hints = Array.isArray(ack.hints) ? ack.hints : [];
          hintsLeft = Math.max(0, 3-hints.length);
          selfGuessedRound = ack.guessed ? room.roundId : null;
          guessFeedback = ack.guessed ? "Ты уже отгадал слово в этом раунде." : "";
        }
        show("game"); renderGame();
        if (!canvasNet.restore(ack.canvas)) canvasNet.repair();
      } else {
        show("lobby"); renderRoom();
      }
      recovery = null;
      setConnection("online", msg.online); say();
      // The server joins the socket room before returning the private snapshot.
      // Replay new events; an echoed round_started / older state must not erase
      // private hints or the recovered drawing.
      for (const [event, fn, data] of task.events) {
        if (event === "round_started" && data?.roundId === snapshot.roundId) continue;
        if (event === "room_state" && data?.serverNow != null &&
            snapshot.serverNow != null && data.serverNow < snapshot.serverNow) continue;
        if (event === "room_state" && data?.roundId === snapshot.roundId &&
            snapshot.phase === "guessing" && data.phase === "choosing") continue;
        fn(data);
      }
    });
  }
  function gameEvent(event, fn) {
    socket.on(event, data => {
      if (recovery) {
        if (recovery.events.length < 1024) recovery.events.push([event,fn,data]);
        else recovery.overflow = true;
        return;
      }
      if (event === "room_state" || playerId) fn(data);
    });
  }
  function attachSocket() {
    if (typeof window.io !== "function") { setConnection("offline", msg.offline); say(msg.noClient); return; }
    socket = window.io("/", {auth: portalTicket ? {portalSession: portalTicket} : {}});
    socket.on("portal_state", showPortal);
    socket.on("connect", () => {
      if (resume) restoreRoom();
      else {setConnection("online", msg.online); if (bannerKind === "network") say();}
      if (portalTicket) socket.emit("portal_pending");
    });
    socket.on("connect_error", () => { setConnection("offline", msg.connecting); if (!notice.textContent || bannerKind === "network") say(msg.connectionError, "network"); });
    socket.on("disconnect", () => {
      const interrupted = Boolean(room || playerId || pending || screen === "lobby" || screen === "game" || screen === "results");
      portalHistory.clear(); lastSavedResult = null; recovery = null;
      setConnection("offline", msg.connecting); clearPending(); renderPortalResult();
      if (resume) { canvasNet.suspend(); say("Восстанавливаем связь с комнатой…", "network"); return; }
      resetRoom();
      if (interrupted) { show("home"); say(msg.disconnected); }
    });
    socket.on("room_error", (e) => { if (pending) say(e?.message || msg.errors[e?.code] || msg.failure); });
    socket.on("room_replaced", () => {
      resetRoom(); show("home"); say("Эта комната открыта в другой вкладке.");
    });
    gameEvent("stroke", data => canvasNet.receive("stroke",data,isArtist()));
    gameEvent("clear_canvas", data => canvasNet.receive("clear_canvas",data,isArtist()));
    gameEvent("canvas_state", data => canvasNet.restore(data));
    gameEvent("room_state", (s) => {
      if (!s || typeof s.code !== "string" || !Array.isArray(s.players)) return;
      if (room && room.code !== s.code) return;
      if (!pending && !playerId) return;
      if (pending?.event === "leave_room") return;
      const previousRound = currentRoundId();
      room = s; observePhaseClock(s);
      if (s.status !== "playing") {
        wordOptions = chosenWord = null;
        byId("artist-word").textContent = "";
        renderWordOptions(false);
      }
      if (s.status === "playing" && previousRound && previousRound !== s.roundId) {
        wordOptions = chosenWord = selfGuessedRound = null;
        hints = []; hintsLeft = 3; guessFeedback = "";
      }
      if (deferredToken && playerId) {saveResume({code:s.code,resumeToken:deferredToken}); deferredToken = null;}
      if (s.status === "playing") {
        round = {...(round || {}), round: s.round, roundId: s.roundId, artistId: s.artistId, phase: s.phase, endsAt: s.endsAt};
        if (screen !== "game") show("game");
        renderGame();
      } else if (screen === "game" || screen === "results") {
        if (gameOver) { show("results"); renderResults(); }
        else { show("lobby"); renderRoom(); }
      } else if (screen === "lobby") {
        renderRoom();
      } else if (playerId) enterIfReady();
    });
    gameEvent("round_started", (payload) => {
      if (!payload || typeof payload.roundId !== "string") return;
      observePhaseClock(payload);
      byId("guess-input").value = "";
      round = {round: payload.round, roundId: payload.roundId, artistId: payload.artistId, phase: payload.phase || "choosing", endsAt: payload.endsAt};
      wordOptions = null; chosenWord = null; selfGuessedRound = null;
      hintsLeft = 3; hints = []; guessFeedback = ""; updateGuessFeedback("");
      if (payload.round === 1) {
        chatMessages = []; gameOver = null;
        for (const [k,r] of portalHistory) {
          if (r.state === "saved" || r.canLogin === false) portalHistory.delete(k);
        }
        portalResultState = null; setPortalLoginError("");
      }
      if (room) {
        room = {...room, status: "playing", round: payload.round, roundId: payload.roundId, artistId: payload.artistId, phase: round.phase, endsAt: payload.endsAt};
      }
      const artist = room?.players.find((p) => p.id === payload.artistId);
      addChat({kind: "system", text: "Раунд " + payload.round + ". Рисует " + (artist?.name || "…") + "."});
      renderHints();
      show("game"); renderGame();
    });
    gameEvent("word_options", (payload) => {
      if (!payload || payload.roundId !== currentRoundId() || !isArtist() || !Array.isArray(payload.options)) return;
      wordOptions = payload; renderGame();
    });
    gameEvent("chosen_word", (payload) => {
      if (!payload || payload.roundId !== currentRoundId() || !isArtist() || typeof payload.word !== "string") return;
      chosenWord = payload.word;
      if (wordOptions && wordOptions.roundId === payload.roundId) wordOptions = {...wordOptions, chosenId: payload.optionId};
      if (round && round.roundId === payload.roundId) round = {...round, phase: "guessing", endsAt: room?.endsAt ?? round.endsAt};
      if (payload.auto) addChat({kind: "system", text: "Время на выбор вышло — слово выбрал сервер."});
      renderGame();
    });
    gameEvent("round_ended", (payload) => {
      if (!payload || (payload.roundId && payload.roundId !== currentRoundId())) return;
      canvasNet.context({id:currentRoundId(),active:false,canDraw:false,isOnline:online});
      if (payload.word) addChat({kind: "system", text: "Раунд " + payload.round + " завершён. Слово: " + payload.word + "."});
      if (payload.reason === "timeout") addChat({kind: "system", text: "Время вышло."});
    });
    gameEvent("hint", (payload) => {
      if (!payload || (payload.roundId && payload.roundId !== currentRoundId()) || isArtist()) return;
      hintsLeft = typeof payload.remaining === "number" ? payload.remaining : hintsLeft;
      if (!hints.some(item => item.index === payload.index)) hints = [...hints, payload];
      renderHints(); renderGame();
    });
    gameEvent("guess_result", (payload) => {
      if (!payload) return;
      if (payload.correct) {
        selfGuessedRound = currentRoundId();
        updateGuessFeedback("Верно! +1 очко.");
      } else if (payload.reason === "wrong") {
        updateGuessFeedback("Неверно. Попробуй ещё.");
      } else if (payload.reason === "already_guessed") {
        selfGuessedRound = currentRoundId();
        updateGuessFeedback("Ты уже отгадал слово в этом раунде.");
      } else if (payload.reason === "artist") {
        updateGuessFeedback("Художник не отвечает на слово.");
      }
      syncButtons();
    });
    gameEvent("guess_made", (payload) => {
      if (!payload) return;
      if (payload.correct) addChat({kind: "correct", text: payload.name + " угадал(а) слово!"});
      else addChat({kind: "guess", name: payload.name, text: payload.text || "…"});
    });
    socket.on("portal_result", (payload) => {
      if (!payload) return;
      const key = payload.resultId || payload.matchId;
      if (!key) return;
      const result = {...payload, resultId: key};
      // Keep outstanding matches selectable across rematch/leave. A settled
      // result from an older match need not stay in this tab's memory.
      if (result.state === "saved" && result.matchId !== gameOver?.matchId) {
        portalHistory.delete(key); lastSavedResult = result;
      }
      else portalHistory.set(key, result);
      if (!portalResultState || result.matchId === gameOver?.matchId) portalResultState = result;
      renderPortalResult();
    });
    gameEvent("game_over", (payload) => {
      if (!payload || !Array.isArray(payload.players)) return;
      gameOver = payload; round = null; wordOptions = chosenWord = null;
      byId("artist-word").textContent = ""; renderWordOptions(false);
      portalResultState = null; setPortalLoginError("");
      if (room) room = {...room, status: "lobby"};
      show("results"); renderResults();
    });
    if (socket.connected) { if (resume) restoreRoom(); else setConnection("online", msg.online); }
  }
  function open(next) {
    if (!validName()) return;
    say(); show(next); if (next === "create" || next === "join") void loadTopics();
  }
  try { nameField.value = localStorage.getItem(tokenKey) || ""; } catch { /* Storage is optional. */ }
  nameField.addEventListener("input", () => { nameField.removeAttribute("aria-invalid"); rememberName(); if (bannerKind !== "network") say(); });
  byId("home-form").addEventListener("submit", (e) => { e.preventDefault(); open("create"); });
  byId("open-join").addEventListener("click", () => open("join"));
  document.querySelectorAll("[data-back]").forEach((b) => b.addEventListener("click", () => { if (!pending) { say(); show("home"); } }));
  byId("topic-retry").addEventListener("click", () => void loadTopics());
  byId("create-form").addEventListener("submit", (e) => {
    e.preventDefault(); if (!selectedTopic) return; request("create_room", {name:nameField.value.trim(), topic:selectedTopic});
  });
  codeField.addEventListener("input", () => {
    const value = codeField.value.replace(/[a-z]/g, (c) => c.toUpperCase());
    if (codeField.value !== value) codeField.value = value;
    codeField.removeAttribute("aria-invalid"); if (bannerKind !== "network") say();
  });
  byId("join-form").addEventListener("submit", (e) => {
    e.preventDefault(); const code = codeField.value.trim();
    if (!/^[A-Z]{4}$/.test(code)) { say(msg.invalidCode); codeField.setAttribute("aria-invalid","true"); codeField.focus(); return; }
    request("join_room",{name:nameField.value.trim(), code});
  });
  byId("start-game").addEventListener("click", () => command("start_game"));
  byId("rematch").addEventListener("click", () => command("rematch"));
  byId("guess-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const input = byId("guess-input"), answer = input.value.trim();
    if (!answer || input.disabled || currentPhase() !== "guessing" || phaseExpired() || isArtist() || pending) return;
    input.value = ""; updateGuessFeedback(""); syncButtons();
    command("guess", {answer, roundId: currentRoundId()});
  });
  byId("guess-input").addEventListener("input", () => syncButtons());
  byId("request-hint").addEventListener("click", () => {
    if (!currentRoundId() || currentPhase() !== "guessing" || isArtist() || pending) return;
    command("request_hint", {roundId: currentRoundId()}, (ack) => {
      if (ack.ok && typeof ack.remaining === "number") {
        hintsLeft = ack.remaining; renderHints(); renderGame();
      }
    });
  });
  byId("portal-login-form").addEventListener("submit", (e) => {
    e.preventDefault();
    if (pending) return;
    const login = byId("portal-login").value.trim();
    const password = byId("portal-password").value;
    if (!login || !password) { setPortalLoginError("Введи логин и пароль."); return; }
    setPortalLoginError("");
    command("portal_login", {login, password}, (ack) => {
      if (!ack.ok) { setPortalLoginError(ack.message || "Не удалось войти."); syncButtons(); return; }
      byId("portal-password").value = "";
    });
  });
  byId("portal-login").addEventListener("input", () => setPortalLoginError(""));
  byId("portal-password").addEventListener("input", () => setPortalLoginError(""));
  byId("portal-dismiss").addEventListener("click", () => { lastSavedResult = null; renderPortalResult(); });
  byId("portal-history").addEventListener("change", (e) => {
    portalResultState = portalHistory.get(e.target.value) || null; renderPortalResult();
  });
  byId("retry-result").addEventListener("click", () => {
    command("retry_result", {matchId: portalResultState?.matchId}, (ack) => {
      if (!ack.ok) { setPortalLoginError(ack.message || "Не удалось сохранить результат."); }
    });
  });
  document.querySelectorAll("[data-leave]").forEach((b) => b.addEventListener("click", () => request("leave_room")));
  byId("copy-code").addEventListener("click", async () => {
    const code = room?.code; if (!code) return; let ok = false;
    try { await navigator.clipboard.writeText(code); ok = true; } catch {
      const range = document.createRange(), sel = window.getSelection();
      range.selectNodeContents(byId("lobby-code")); sel?.removeAllRanges(); sel?.addRange(range);
      try { ok = document.execCommand("copy"); } catch { /* Selection remains for manual copy. */ }
      if (ok) sel?.removeAllRanges();
    }
    if (room?.code === code) byId("copy-status").textContent = ok ? msg.copied : msg.copyManually + code;
  });
  byId("open-rules").addEventListener("click", () => rules.showModal());
  byId("close-rules").addEventListener("click", () => rules.close());
  rules.addEventListener("click", (e) => { if (e.target === rules) rules.close(); });
  setInterval(updateTimer, 250);
  syncButtons(); attachSocket();
})();
