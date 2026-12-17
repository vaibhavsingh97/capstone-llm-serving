// Little's: chat UI for the INFO7375 capstone gateway. Plain JS, no build step.
// Talks only to the same origin: POST /v1/chat (stream:true) and GET /metrics.
// Saved chats live in this browser's localStorage; the API stays stateless and
// nothing about a conversation is stored on the server.
"use strict";

const $ = (sel) => document.querySelector(sel);
const conversation = $("#conversation");
const input = $("#composer-input");
const sendBtn = $("#send");
const stopBtn = $("#stop");
const welcome = $("#welcome");

const state = {
  chatId: 0,          // bumps on New chat; late events from an old chat are ignored
  history: [],        // [{role, content}] sent to the stateless API every turn
  currentId: null,    // id of the saved chat on screen (null = not saved yet)
  inflight: null,     // {controller, chatId}
  slots: 4,
  userId: "web-" + Math.random().toString(36).slice(2, 10), // a label, not an identity
};

// ---------------------------------------------------------------------------
// Safe rendering: build DOM nodes, never innerHTML with model text.
// Supports paragraphs, **bold**, `code`, fenced code and simple lists.
// ---------------------------------------------------------------------------
function inline(parent, text) {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  for (const part of parts) {
    if (!part) continue;
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
      const b = document.createElement("strong"); b.textContent = part.slice(2, -2); parent.appendChild(b);
    } else if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
      const c = document.createElement("code"); c.textContent = part.slice(1, -1); parent.appendChild(c);
    } else {
      parent.appendChild(document.createTextNode(part));
    }
  }
}

function render(el, text) {
  el.replaceChildren();
  const blocks = text.split(/```/);
  blocks.forEach((block, i) => {
    if (i % 2 === 1) {
      const pre = document.createElement("pre"); const code = document.createElement("code");
      code.textContent = block.replace(/^[a-zA-Z0-9_-]*\n/, ""); pre.appendChild(code); el.appendChild(pre);
      return;
    }
    let list = null;
    for (const para of block.split(/\n{2,}/)) {
      const lines = para.split("\n");
      const isList = lines.every((l) => /^\s*([-*]|\d+[.)])\s+/.test(l) || !l.trim());
      if (isList && para.trim()) {
        const ordered = /^\s*\d/.test(lines.find((l) => l.trim()) || "");
        list = document.createElement(ordered ? "ol" : "ul");
        for (const l of lines) {
          if (!l.trim()) continue;
          const li = document.createElement("li"); inline(li, l.replace(/^\s*([-*]|\d+[.)])\s+/, "")); list.appendChild(li);
        }
        el.appendChild(list);
      } else if (para.trim()) {
        const p = document.createElement("p");
        lines.forEach((l, j) => { if (j) p.appendChild(document.createElement("br")); inline(p, l); });
        el.appendChild(p);
      }
    }
  });
}

// ---------------------------------------------------------------------------
// Saved chats (browser only). Plain HTTP and an unverified user_id make
// server-side history unsafe here, so history never leaves this browser.
// ---------------------------------------------------------------------------
const STORE_KEY = "littles.chats.v1";
const MAX_CHATS = 50;

function validChat(c) {
  return c && typeof c.id === "string" && typeof c.title === "string" && Array.isArray(c.messages) &&
    c.messages.every((m) => m && (m.role === "user" || m.role === "assistant") && typeof m.content === "string");
}

function loadChats() {
  try {
    const list = JSON.parse(localStorage.getItem(STORE_KEY) || "[]");
    return Array.isArray(list) ? list.filter(validChat) : [];
  } catch (_) {
    return [];   // storage disabled or corrupted: behave as if empty
  }
}

function saveChats(list) {
  let keep = list.slice(0, MAX_CHATS);
  while (true) {
    try { localStorage.setItem(STORE_KEY, JSON.stringify(keep)); return true; }
    catch (_) {
      if (keep.length <= 1) return false;   // quota full or storage blocked
      keep = keep.slice(0, -1);             // drop the oldest chat and retry
    }
  }
}

function titleFrom(text) {
  const t = text.replace(/\s+/g, " ").trim();
  return t.length > 60 ? t.slice(0, 57) + "..." : t;
}

function persistCurrent() {
  if (!state.history.length) return;
  const chats = loadChats();
  const now = Date.now();
  let chat = state.currentId && chats.find((c) => c.id === state.currentId);
  if (!chat) {
    chat = { id: "c" + now.toString(36) + Math.random().toString(36).slice(2, 6), title: titleFrom(state.history[0].content), created: now };
    state.currentId = chat.id;
  }
  chat.messages = state.history.slice();
  chat.updated = now;
  saveChats([chat].concat(chats.filter((c) => c.id !== chat.id)));
  renderHistory(); updateExport();
}

function whenText(ms) {
  const d = new Date(ms);
  return d.toDateString() === new Date().toDateString()
    ? d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
    : d.toLocaleDateString([], { month: "short", day: "numeric" });
}

function snippetInto(el, text, q) {
  // Text around the first match, with the match wrapped in <mark> (DOM nodes, no innerHTML).
  const flat = text.replace(/\s+/g, " ");
  const i = flat.toLowerCase().indexOf(q);
  const start = Math.max(0, i - 30);
  const end = Math.min(flat.length, i + q.length + 50);
  el.append((start > 0 ? "..." : "") + flat.slice(start, i));
  const m = document.createElement("mark"); m.textContent = flat.slice(i, i + q.length); el.appendChild(m);
  el.append(flat.slice(i + q.length, end) + (end < flat.length ? "..." : ""));
}

function renderHistory() {
  const q = $("#history-search").value.trim().toLowerCase();
  const list = $("#history-list");
  list.replaceChildren();
  const chats = loadChats();
  let shown = 0;
  for (const chat of chats) {
    const hit = q ? chat.messages.find((m) => m.content.toLowerCase().includes(q)) : null;
    if (q && !hit && !chat.title.toLowerCase().includes(q)) continue;
    shown += 1;
    const li = document.createElement("li");
    const open = document.createElement("button");
    open.type = "button"; open.className = "chat-item" + (chat.id === state.currentId ? " active" : "");
    if (chat.id === state.currentId) open.setAttribute("aria-current", "true");
    const title = document.createElement("span"); title.className = "chat-title"; title.textContent = chat.title;
    const meta = document.createElement("span"); meta.className = "chat-meta";
    if (hit) snippetInto(meta, hit.content, q);
    else {
      const asked = chat.messages.filter((m) => m.role === "user").length;
      meta.textContent = whenText(chat.updated || chat.created) + " - " + asked + (asked === 1 ? " question" : " questions");
    }
    open.append(title, meta);
    open.onclick = () => openChat(chat.id);
    const del = document.createElement("button");
    del.type = "button"; del.className = "chat-del"; del.textContent = "x";
    del.setAttribute("aria-label", "Delete chat: " + chat.title);
    del.onclick = () => deleteChat(chat.id);
    li.append(open, del);
    list.appendChild(li);
  }
  const empty = $("#history-empty");
  empty.hidden = shown > 0;
  empty.textContent = chats.length ? "No saved chats match \"" + q + "\"." : "No saved chats yet. Your chats appear here after the first answer.";
  $("#clear-history").hidden = chats.length === 0;
}

function clearScreen() {
  if (state.inflight) state.inflight.controller.abort();
  state.inflight = null;
  state.chatId += 1;   // late events from the previous chat are ignored
  conversation.querySelectorAll(".turn, .status").forEach((n) => n.remove());
  setBusy(false);
}

function openChat(id) {
  const chat = loadChats().find((c) => c.id === id);
  if (!chat) { renderHistory(); return; }
  clearScreen();
  state.currentId = chat.id;
  state.history = chat.messages.slice();
  welcome.hidden = true;
  for (const m of chat.messages) {
    if (m.role === "user") { addUserTurn(m.content); continue; }
    const turn = addAssistantTurn();
    render(turn.answer, m.content);
    turn.node.querySelector(".ran").remove();   // run stats are not saved
    turn.copy.onclick = () => copyText(turn.copy, m.content);
    attachSpeak(turn.speak, () => m.content);
  }
  renderHistory(); updateExport();
  if (window.matchMedia("(max-width: 640px)").matches) setSidebar(false);
  scrollDown(); input.focus();
}

function deleteChat(id) {
  saveChats(loadChats().filter((c) => c.id !== id));
  if (id === state.currentId) newChat(); else renderHistory();
}

function newChat() {
  clearScreen();
  state.history = []; state.currentId = null;
  if ("speechSynthesis" in window) speechSynthesis.cancel();
  welcome.hidden = false; renderHistory(); updateExport(); input.focus();
}

function setSidebar(open) {
  document.body.classList.toggle("side-closed", !open);
  $("#history-toggle").setAttribute("aria-expanded", String(open));
}

// Read aloud with the browser's own speech engine (nothing is sent anywhere).
function plainText(md) {
  return md.replace(/```[\s\S]*?```/g, " (code block) ").replace(/[*`#>]/g, "").replace(/\s+/g, " ").trim();
}

function attachSpeak(btn, getText) {
  if (!("speechSynthesis" in window)) return;
  btn.hidden = false;
  btn.onclick = () => {
    if (btn.dataset.speaking) { speechSynthesis.cancel(); return; }
    speechSynthesis.cancel();
    document.querySelectorAll(".speak[data-speaking]").forEach((b) => { delete b.dataset.speaking; b.textContent = "Read aloud"; });
    const u = new SpeechSynthesisUtterance(plainText(getText()));
    const done = () => { delete btn.dataset.speaking; btn.textContent = "Read aloud"; };
    u.onend = done; u.onerror = done;
    btn.dataset.speaking = "1"; btn.textContent = "Stop reading";
    speechSynthesis.speak(u);
  };
}

// Export the chat on screen as a Markdown file (built in the browser).
function exportChat() {
  if (!state.history.length) return;
  const title = titleFrom(state.history[0].content);
  const lines = ["# " + title, "", "Exported from Little's on " + new Date().toLocaleString() + ".", ""];
  for (const m of state.history) {
    lines.push(m.role === "user" ? "**You:**" : "**Little's:**", "", m.content, "");
  }
  const blob = new Blob([lines.join("\n")], { type: "text/markdown" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = (title.replace(/[^a-z0-9]+/gi, "-").replace(/^-+|-+$/g, "").toLowerCase().slice(0, 50) || "chat") + ".md";
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

function updateExport() { $("#export-chat").disabled = state.history.length === 0; }

async function copyText(btn, text) {
  try { await navigator.clipboard.writeText(text); btn.textContent = "Copied"; }
  catch (_) { btn.textContent = "Copy failed"; }
  setTimeout(() => (btn.textContent = "Copy"), 1500);
}

function scrollDown() { const m = $("#main"); m.scrollTop = m.scrollHeight; }

function addUserTurn(text) {
  const node = $("#tpl-turn-user").content.firstElementChild.cloneNode(true);
  node.querySelector(".bubble").textContent = text;
  conversation.appendChild(node);
}

function addAssistantTurn() {
  const node = $("#tpl-turn-assistant").content.firstElementChild.cloneNode(true);
  conversation.appendChild(node);
  return {
    node,
    answer: node.querySelector(".answer"),
    status: node.querySelector(".status"),
    grid: node.querySelector(".ran-grid"),
    tools: node.querySelector(".tools"),
    copy: node.querySelector(".copy"),
    speak: node.querySelector(".speak"),
  };
}

function setRan(turn, rows) {
  turn.grid.replaceChildren();
  for (const [k, v] of rows) {
    const dt = document.createElement("dt"); dt.textContent = k;
    const dd = document.createElement("dd"); dd.textContent = v;
    turn.grid.append(dt, dd);
  }
}

function fmtMs(v) { return v == null ? "n/a" : (v >= 1000 ? (v / 1000).toFixed(2) + " s" : Math.round(v) + " ms"); }

function setBusy(busy) {
  sendBtn.hidden = busy; stopBtn.hidden = !busy;
  conversation.setAttribute("aria-busy", busy ? "true" : "false");
}

// ---------------------------------------------------------------------------
// SSE over fetch: frames can be split anywhere, including inside a UTF-8 char.
// ---------------------------------------------------------------------------
async function* sseEvents(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");   // stream:true keeps partial characters
  let buf = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let idx;
    while ((idx = buf.indexOf("\n\n")) !== -1) {
      const record = buf.slice(0, idx); buf = buf.slice(idx + 2);
      const data = record.split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5).replace(/^ /, "")).join("\n");
      if (!data) continue;  // comments / heartbeats carry no data
      yield JSON.parse(data);
    }
  }
  buf += decoder.decode();
  if (buf.trim()) throw new Error("stream ended inside a frame");
}

// ---------------------------------------------------------------------------
// Sending
// ---------------------------------------------------------------------------
async function send(text) {
  text = text.trim();
  if (!text || state.inflight) return;
  welcome.hidden = true;
  const myChat = state.chatId;
  addUserTurn(text);
  const priorHistory = state.history.slice();
  const turn = addAssistantTurn();
  const controller = new AbortController();
  state.inflight = { controller, chatId: myChat };
  input.value = ""; autosize(); setBusy(true);

  const t0 = performance.now();
  let firstVisible = null;
  let answer = "";
  let terminal = null;
  turn.answer.classList.add("typing");
  scrollDown();

  try {
    const resp = await fetch("/v1/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ messages: priorHistory.concat([{ role: "user", content: text }]), max_tokens: 300, stream: true, user_id: state.userId }),
      signal: controller.signal,
    });
    if (myChat !== state.chatId) return;
    if (!resp.ok) {
      let body = {};
      try { body = await resp.json(); } catch (_) { /* not JSON */ }
      turn.answer.classList.remove("typing");
      showRejection(turn, resp.status, body, resp.headers.get("Retry-After"), text);
      turn.node.remove();          // keep the conversation clean; the message goes back in the box
      conversation.querySelector(".turn.user:last-of-type")?.remove();
      return;
    }
    for await (const ev of sseEvents(resp)) {
      if (myChat !== state.chatId) return;   // stale answer from a previous chat
      if (ev.type === "delta") {
        if (firstVisible === null) firstVisible = performance.now() - t0;
        answer += ev.text; render(turn.answer, answer); scrollDown();
      } else if (ev.type === "done" || ev.type === "error") {
        terminal = ev;
      }
    }
    turn.answer.classList.remove("typing");
    if (!terminal) throw new Error("The stream ended without a final event.");
    if (terminal.type === "error") {
      turn.status.className = "status err";
      turn.status.textContent = terminal.error === "blocked"
        ? "This answer was stopped by the safety policy."
        : "The answer could not finish: " + (terminal.message || terminal.error);
    } else {
      state.history = priorHistory.concat([{ role: "user", content: text }, { role: "assistant", content: answer }]);
      persistCurrent();
    }
    fillRan(turn, terminal, firstVisible, performance.now() - t0, resp.headers.get("X-Request-ID"));
  } catch (err) {
    if (myChat !== state.chatId) return;
    turn.answer.classList.remove("typing");
    if (err.name === "AbortError") {
      turn.status.className = "status note";
      turn.status.textContent = answer ? "Stopped. The seat was released." : "Stopped before the first word.";
      if (answer) {
        state.history = priorHistory.concat([{ role: "user", content: text }, { role: "assistant", content: answer }]);
        persistCurrent();
      }
    } else {
      turn.status.className = "status err";
      turn.status.textContent = "Connection problem: " + err.message + " Your message is back in the box.";
      input.value = text; autosize();
    }
    fillRan(turn, null, firstVisible, performance.now() - t0, null);
  } finally {
    if (state.inflight && state.inflight.controller === controller) state.inflight = null;
    if (myChat === state.chatId) setBusy(false);
    refreshMetrics();
  }
  turn.copy.onclick = () => copyText(turn.copy, answer);
  if (answer) attachSpeak(turn.speak, () => answer);
}

function fillRan(turn, terminal, firstVisible, wall, requestId) {
  const t = terminal && terminal.type === "done" ? terminal : {};
  setRan(turn, [
    ["first words on screen", fmtMs(firstVisible)],
    ["server first token", fmtMs(t.ttft_ms)],
    ["output tokens", t.output_tokens ?? "n/a"],
    ["generation rate", t.tokens_per_second != null ? t.tokens_per_second + " tok/s" : "n/a"],
    ["server total", fmtMs(t.total_ms)],
    ["wall time here", fmtMs(wall)],
    ["input tokens", t.input_tokens ?? "n/a"],
    ["request id", requestId || t.request_id || "n/a"],
  ]);
}

function showRejection(_turn, status, body, retryHeader, text) {
  const box = document.createElement("div");
  box.setAttribute("role", "alert");
  const retry = parseInt(retryHeader || body.retry_after_s || "0", 10) || 0;
  if (status === 429) {
    box.className = "status warn";
    const title = document.createElement("strong");
    title.textContent = body.error === "capacity_full"
      ? "All " + (body.slots || state.slots) + " seats are taken right now."
      : "You have used your share for the moment.";
    const msg = document.createElement("span");
    msg.textContent = body.error === "capacity_full"
      ? " Instead of making you wait in a hidden queue, the gateway said no straight away. Nothing was generated for this request."
      : " This label is over its token budget (" + (body.limit || "limit") + ").";
    const row = document.createElement("div"); row.className = "row";
    const count = document.createElement("span");
    const btn = document.createElement("button"); btn.type = "button"; btn.className = "secondary"; btn.textContent = "Retry now";
    btn.onclick = () => { box.remove(); send(text); };
    // "Retry for me": wait the gateway's Retry-After plus 0-2 s of random jitter
    // (so a room full of people does not come back in the same second), then
    // send once. A second 429 shows a new card; nothing retries forever.
    const auto = document.createElement("button"); auto.type = "button"; auto.className = "secondary"; auto.textContent = "Retry for me";
    let autoOn = false;
    const myChatAtReject = state.chatId;
    const fire = () => setTimeout(() => {
      if (!box.isConnected || myChatAtReject !== state.chatId || state.inflight) return;
      box.remove(); send(text);
    }, Math.random() * 2000);
    auto.onclick = () => { autoOn = true; auto.disabled = true; auto.textContent = "Retrying automatically"; if (left <= 0) fire(); };
    row.append(count, btn, auto);
    box.append(title, msg, row);
    let left = retry;
    const tick = () => {
      count.textContent = left > 0 ? "Suggested retry in " + left + " s" : "You can retry now.";
      if (left <= 0 && autoOn) { fire(); return; }
      if (left-- > 0 && box.isConnected) setTimeout(tick, 1000);
    };
    box.startCountdown = tick;
  } else {
    box.className = "status err";
    const title = document.createElement("strong");
    title.textContent = status === 400 && body.error === "blocked" ? "That request was blocked by the safety policy."
      : body.error === "context_too_long" ? "This conversation is too long for one slot."
      : "The request was not accepted (" + status + ").";
    const msg = document.createElement("span");
    msg.textContent = body.error === "context_too_long"
      ? " The whole conversation is sent with every message and it no longer fits. Start a new chat to continue."
      : " " + (body.message || body.error || "");
    box.append(title, msg);
  }
  conversation.appendChild(box);
  if (box.startCountdown) box.startCountdown();
  input.value = text; autosize(); input.focus();
  scrollDown();
}

// ---------------------------------------------------------------------------
// Live seats (real data from GET /metrics; marked stale when old)
// ---------------------------------------------------------------------------
async function refreshMetrics() {
  try {
    const r = await fetch("/metrics", { cache: "no-store" });
    const m = await r.json();
    state.slots = m.config.slots;
    const reserved = m.gateway.reservations_in_use;
    const inf = m.inference;
    const dots = $("#seat-dots"); dots.replaceChildren();
    for (let i = 0; i < m.gateway.capacity; i++) {
      const d = document.createElement("span"); d.className = "dot" + (i < reserved ? " on" : ""); dots.appendChild(d);
    }
    $("#seats").classList.toggle("stale", !!inf.stale);
    $("#seats-label").textContent = reserved + " of " + m.gateway.capacity + " seats busy";
    $("#p-reserved").textContent = reserved + " / " + m.gateway.capacity;
    $("#p-busy").textContent = inf.stale ? "unavailable" : inf.slots_busy + " busy / " + inf.requests_deferred + " queued";
    $("#p-busy-hint").textContent = inf.stale ? "No fresh sample from llama-server." : "Sampled " + inf.sample_age_s + " s ago from llama-server.";
    const rj = m.counters.rejected;
    $("#p-rejected").textContent = rj.capacity_full + " / " + rj.rate_limited;
    const rc = m.recent;
    $("#p-recent").textContent = rc.completed_n + " done, " + (rc.ttft_ms_p50 == null ? "n/a" : fmtMs(rc.ttft_ms_p50));
    $("#model-label").textContent = m.model + " - " + m.gateway.capacity + " slots x " + m.config.context_per_slot +
      " context. A class project, not a commercial service. Do not send private information.";
  } catch (_) {
    $("#seats").classList.add("stale");
    $("#seats-label").textContent = "Seats: unavailable";
  }
}

// ---------------------------------------------------------------------------
// Wiring
// ---------------------------------------------------------------------------
function autosize() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 200) + "px"; }

$("#composer").addEventListener("submit", (e) => { e.preventDefault(); send(input.value); });
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(input.value); }
});
input.addEventListener("input", autosize);
stopBtn.addEventListener("click", () => { if (state.inflight) state.inflight.controller.abort(); });
$("#new-chat").addEventListener("click", newChat);
$("#history-search").addEventListener("input", renderHistory);
$("#side-close").addEventListener("click", () => setSidebar(false));
$("#export-chat").addEventListener("click", exportChat);
document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
    e.preventDefault(); setSidebar(true); $("#history-search").focus(); $("#history-search").select();
  }
});
$("#history-toggle").addEventListener("click", () => setSidebar(document.body.classList.contains("side-closed")));
$("#clear-history").addEventListener("click", () => {
  if (!confirm("Delete all saved chats from this browser?")) return;
  saveChats([]); newChat();
});
document.querySelectorAll(".starter").forEach((b) => b.addEventListener("click", () => send(b.textContent)));
$("#seats").addEventListener("click", () => {
  const panel = $("#seats-panel"); panel.hidden = !panel.hidden;
  $("#seats").setAttribute("aria-expanded", String(!panel.hidden));
});
setSidebar(!window.matchMedia("(max-width: 640px)").matches);
renderHistory();
refreshMetrics();
setInterval(() => { if (!document.hidden) refreshMetrics(); }, 2000);
input.focus();
