// Little's live status: renders GET /metrics every 2 s. Plain JS; builds DOM nodes, never raw HTML strings.
"use strict";
const $ = (s) => document.querySelector(s);
const history = [];          // [{seats, rej}] last 60 refreshes = 2 minutes
let lastRejected = null;

function setDL(el, rows) {
  el.replaceChildren();
  for (const [k, v] of rows) {
    const dt = document.createElement("dt"); dt.textContent = k;
    const dd = document.createElement("dd"); dd.textContent = v;
    el.append(dt, dd);
  }
}
const fmtMs = (v) => (v == null ? "n/a" : v >= 1000 ? (v / 1000).toFixed(1) + " s" : Math.round(v) + " ms");
const ago = (s) => (s == null ? "-" : s < 60 ? Math.round(s) + " s ago" : Math.round(s / 60) + " min ago");

function render(m) {
  const g = m.gateway, inf = m.inference, c = m.counters, rc = m.recent, cl = m.cluster || {};
  $("#st-model").textContent = m.model + " - " + m.config.slots + " slots x " + m.config.context_per_slot + " context";
  const busy = g.reservations_in_use > 0;
  const st = $("#st-state");
  st.className = "badge " + (g.breaker.state !== "closed" ? "bad" : busy ? "busy" : "ok");
  st.textContent = g.breaker.state !== "closed" ? "Breaker " + g.breaker.state : busy ? "Serving" : (m.drained ? "Idle and drained" : "Idle");
  $("#st-sub").textContent = (cl.mode === "redis" ? cl.gateways_heard + " gateways sharing seats through Redis" : "One gateway") +
    ". This refresh was answered by " + (cl.gateway_id || "the gateway") + " at " + new Date().toLocaleTimeString() + ".";

  // KPIs
  $("#k-seats").textContent = g.reservations_in_use + " / " + g.capacity;
  const dots = $("#k-dots"); dots.replaceChildren();
  for (let i = 0; i < g.capacity; i++) { const d = document.createElement("span"); d.className = "dot" + (i < g.reservations_in_use ? " on" : ""); dots.appendChild(d); }
  $("#k-seats-hint").textContent = g.oldest_reservation_age_s == null ? "No request is holding a seat." : "Oldest seat held for " + g.oldest_reservation_age_s + " s.";
  $("#k-model").textContent = inf.stale ? "no sample" : inf.slots_busy + " / " + inf.requests_deferred;
  $("#k-model-hint").textContent = inf.stale ? "No fresh sample from llama-server." : "Busy slots / queued. Queued should stay 0.";
  $("#k-recent").textContent = rc.completed_n;
  $("#k-recent-hint").textContent = "First-token median " + fmtMs(rc.ttft_ms_p50) + ", " + rc.aggregate_output_tokens_per_second + " tokens/s overall.";
  const rejTotal = cl.mode === "redis" ? cl.rejected_total : c.rejected_429_total;
  $("#k-429").textContent = rejTotal;
  $("#k-429").className = "st-big" + (rejTotal > 0 ? " warn" : "");
  $("#k-429-hint").textContent = "Seats full " + c.rejected.capacity_full + ", over quota " + c.rejected.rate_limited + (cl.mode === "redis" ? " (on this gateway; total is cluster-wide)." : ".");

  // history
  const newRej = lastRejected == null ? 0 : Math.max(0, rejTotal - lastRejected);
  lastRejected = rejTotal;
  history.push({ seats: g.reservations_in_use, rej: newRej, cap: g.capacity });
  while (history.length > 60) history.shift();
  const bars = $("#h-bars"); bars.replaceChildren();
  const top = Math.max(g.capacity, ...history.map((h) => h.seats + h.rej));
  for (const h of history) {
    const col = document.createElement("div"); col.className = "col";
    const s = document.createElement("div"); s.className = "seat"; s.style.height = (100 * h.seats / top) + "%";
    const r = document.createElement("div"); r.className = "rej"; r.style.height = (100 * h.rej / top) + "%";
    col.append(s, r); bars.appendChild(col);
  }

  // gateways
  const tb = $("#t-gw tbody"); tb.replaceChildren();
  const per = cl.per_gateway || {};
  const ids = Object.keys(per);
  if (!ids.length) {
    const tr = document.createElement("tr"); const td = document.createElement("td"); td.colSpan = 4;
    td.textContent = cl.mode === "redis" ? "No events yet." : "Single gateway (no Redis)."; tr.appendChild(td); tb.appendChild(tr);
  }
  for (const id of ids) {
    const p = per[id]; const tr = document.createElement("tr"); if (p.self) tr.className = "self";
    const refused = Object.values(p.rejected || {}).reduce((a, b) => a + b, 0);
    for (const v of [id, p.completed, refused, ago(p.last_heard_s)]) { const td = document.createElement("td"); td.textContent = v; tr.appendChild(td); }
    tb.appendChild(tr);
  }
  setDL($("#d-cluster"), cl.mode === "redis" ? [
    ["Seat store errors", cl.seat_store_errors],
    ["Seat expiry", cl.seat_ttl_s + " s"],
    ["Fan-out sent / heard", cl.fanout.published + " / " + cl.fanout.received],
    ["Fan-out errors", cl.fanout.errors],
  ] : [["Mode", "single gateway"]]);

  // breaker
  const b = g.breaker; const bs = $("#b-state");
  bs.textContent = b.state === "closed" ? "Closed (healthy)" : b.state === "open" ? "Open" : "Half-open";
  bs.className = "st-big " + (b.state === "closed" ? "good" : "warn");
  setDL($("#d-breaker"), [["Failures in a row", b.consecutive_failures + " of " + b.threshold], ["Times opened", b.opens], ["Refused while open", b.short_circuited], ["Open for", b.open_s + " s"]]);

  // counters
  const rows = [["Admitted", c.admitted], ["Completed", c.completed], ["Stopped by the user", c.aborted], ["Upstream errors", c.upstream_errors], ["Timeouts", c.timeouts]];
  for (const [k, v] of Object.entries(c.rejected)) if (v) rows.push(["Refused: " + k.replace(/_/g, " "), v]);
  setDL($("#d-counters"), rows);

  const sec = m.security || {};
  setDL($("#d-security"), [["Control tokens removed", sec.control_tokens_removed ?? "-"], ["Requests that had them", sec.requests_with_control_tokens ?? "-"], ["Injection phrasing flagged", sec.injection_phrasing_flagged ?? "-"], ["Debug endpoints", m.config.diagnostic_mode === "public" ? "closed" : "open"]]);
  const q = m.quota;
  setDL($("#d-quota"), q.policy === "off" ? [["Policy", "off"]] : [["Policy", q.policy], ["Per label", q.per_label.rpm + " req/min, " + q.per_label.otpm + " output tokens/min"], ["Overall", q.global.rpm + " req/min"], ["Labels tracked", q.tracked_labels]]);
  setDL($("#d-config"), [["Slots", m.config.slots + " (" + m.config.inference_tasks + " model task)"], ["Context per slot", m.config.context_per_slot + " tokens"], ["Max output", m.config.max_output_tokens + " tokens"], ["llama.cpp build", inf.build || "-"], ["Capacity check", inf.capacity_check]]);
}

async function refresh() {
  try {
    const r = await fetch("/metrics", { cache: "no-store" });
    render(await r.json());
  } catch (e) {
    const st = $("#st-state"); st.className = "badge bad"; st.textContent = "Cannot reach /metrics";
  }
}
refresh();
setInterval(() => { if (!document.hidden) refresh(); }, 2000);
