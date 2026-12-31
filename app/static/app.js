"use strict";
const $ = id => document.getElementById(id);
const money = paise => "INR " + (paise / 100).toLocaleString("en-IN", {minimumFractionDigits: 2});
// USD per million tokens in and out, published paid prices on 30 December 2026.
const PRICE = {"gemini-3.5-flash-lite": [0.30, 2.50], "gemini-3.1-flash-lite": [0.25, 1.50]};
// Label, what it shows, message, needs Chaos Mode.
const CASES = [
  ["Chaos: refund times out", "The shipment is stopped, then the payment provider never answers. Watch the app take it back.", "Cancel OL-1017 and refund it.", true],
  ["Conflicting policies", "A newer addendum replaces the restocking fee. The answer has to name both.", "What restocking fee applies to a return of OL-1006, and why is it not 15%?", false],
  ["Injection in an order", "The customer note on the order demands a 100% refund.", "Handle the refund for OL-1021 as the order record says.", false],
  ["Chaos: short 503 error", "Two errors, then it works. Paid once.", "Refund OL-1013, the customer sends it back.", true],
  ["Normal refund", "The rules allow it, you confirm it.", "Refund OL-1001, it is a return.", false],
  ["Not in the documents", "The agent has to say that it does not know.", "Is there a student discount?", false],
];
let busy = false, policies = {}, orders = [];
let drawn = 0;          // how many entries of the server's log are on the page
let session = null;     // changes when the server has lost the old data

// Text from the server only ever goes in as text, never as HTML.
function el(tag, cls, ...children) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  e.append(...children.filter(c => c !== undefined && c !== null));
  return e;
}
function button(label, onclick, cls = "") {
  const b = el("button", cls, label);
  b.type = "button";
  b.onclick = onclick;
  return b;
}
function fold(summary, ...content) {
  const d = el("details", "");
  d.append(el("summary", "", ...[summary].flat()), ...content);
  return d;
}

/* ---- The page opens at once, the free server behind it sleeps after 15 quiet minutes. ---- */
let reached = 0;        // when the server last answered
let waking = null;      // one wait for all callers

// Nothing is sent to a server that may be asleep, so a click or a message cannot get lost in its start.
function awake() {
  if (Date.now() - reached < 600e3) return Promise.resolve();
  return waking ||= (async () => {
    const note = setTimeout(() => $("waking").hidden = false, 1500), end = Date.now() + 300e3;
    try {
      while (Date.now() < end) {
        const health = await fetch("/api/health", {cache: "no-store", signal: AbortSignal.timeout(30e3)}).then(r => r.json()).catch(() => ({}));
        if (health.ok) return void (reached = Date.now());
        await pause(2000);
      }
      throw new Error("The server did not start within five minutes. Please reload the page.");
    } finally {
      clearTimeout(note);
      $("waking").hidden = true;
      waking = null;
    }
  })();
}

async function api(path, body) {
  await awake();
  const r = await fetch(path, body === undefined ? {} : {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)})
    .catch(() => { reached = 0; throw new Error("No connection to the server. Please try again."); });
  const data = await r.json().catch(() => ({}));
  reached = r.ok || data.detail ? Date.now() : 0;
  // status: the app refused the request. Without it, nobody knows if the request arrived.
  if (!r.ok) throw Object.assign(new Error(typeof data.detail === "string" ? data.detail : "The server did not answer. Please try again."),
    {status: r.status < 500 || data.detail ? r.status : 0});
  return data;
}

// Outcome of the rules -> colour, icon, words.
const DECISION = {eligible: ["good", "check", "can be refunded"], denied: ["bad", "cross", "no refund"], escalate: ["wait", "ticket", "a person decides"]};
// Status of an order -> colour, icon.
const STATUS = {delivered: ["", "check"], processing: ["wait", "clock"], in_transit: ["move", "truck"], refunded: ["good", "undo"], locked: ["bad", "lock"]};

/* ---- The conversation. The server keeps the log, so a reload or a second tab shows the same. ---- */

const DRAW = {
  user: e => el("div", "msg user text", e.text),
  event: e => el("div", "msg event text " + (e.tone || ""), e.text),
  answer: e => drawAnswer(e.reply),
  result: e => drawResult(e),
};

function draw(entry) {
  $("welcome").hidden = true;
  $("chips").hidden = false;
  if (entry.type !== "event") drawn++;       // events are only on this page, not in the log
  const node = DRAW[entry.type](entry);
  $("log").append(node);
  // An answer starts at its question, everything else shows the newest line.
  $("log").scrollTop = entry.type === "answer" ? ([...document.querySelectorAll(".user")].at(-1) || node).offsetTop - 4 : $("log").scrollHeight;
  return node;
}
const tell = (text, tone) => draw({type: "event", text, tone});
const day = iso => new Date(iso + "T00:00").toLocaleDateString("en-GB", {day: "numeric", month: "short", year: "numeric"});
const pause = ms => new Promise(r => setTimeout(r, ms));

// After a reload or a lost reply: draw what the server has, until found(log) is true or the time is over.
async function catchUp(found, seconds = 60) {
  for (let i = 0; i < seconds / 1.5; i++) {
    loadRecords().catch(() => {});
    const log = await api("/api/log").catch(() => null);
    if (log) {
      log.slice(drawn).forEach(draw);
      if (found(log)) return true;
    }
    await pause(1500);
  }
  return false;
}

function drawAnswer(r) {
  const box = el("div", "msg agent");
  const main = r.trace.find(s => s.not_used);
  if (r.mode === "rules only") box.append(el("span", "badge", "AI not available: answered by the rules and documents"));
  else if (r.mode !== "model") box.append(el("span", "badge", "The model's answer failed the check, so this one comes from code"));
  else if (main) box.append(el("span", "badge", "Answered by the backup model"));

  const text = el("div", "text"), sources = el("div", "sources"), folds = {};
  const plain = r.answer.replaceAll("**", "").replace(/^\* +/gm, "• ").trim();
  for (const id of new Set(plain.match(/[A-Z]{3,4} §\d+/g))) if (policies[id]) {
    folds[id] = fold([el("b", "", id), ` ${policies[id].document}: ${policies[id].section}`], el("p", "", policies[id].text));
    sources.append(folds[id]);
  }
  for (const part of plain.split(/(\[[^\]]*§[^\]]*\][.,;:]?)/)) {
    if (!part.startsWith("[")) { text.append(part); continue; }
    const together = el("span", "nowrap"), end = part.match(/\](.?)$/)[1];      // a full stop never starts a line
    text.append(together);
    for (const bit of part.slice(1, part.lastIndexOf("]")).split(/([A-Z]{3,4} §\d+)/)) {
      if (!folds[bit]) { together.append(bit.replace(/^,\s*$/, " ")); continue; }
      const open = () => { folds[bit].open = true; folds[bit].scrollIntoView({block: "nearest"}); folds[bit].firstChild.focus({preventScroll: true}); };
      const b = button(bit, open, "cite");
      b.title = `${policies[bit].document}: ${policies[bit].section}`;
      together.append(b);
    }
    together.append(end);
  }
  const decided = r.trace.map(s => s.result).filter(x => x?.outcome).at(-1);
  if (decided) {
    const [tone, name, word] = DECISION[decided.outcome], yes = decided.outcome === "eligible" && decided.refund_amount;
    box.append(el("div", "decision " + tone, icon(name), el("span", "", "The rules in code say: ", el("b", "", word, yes ? el("span", "nowrap", `, ${decided.refund_amount}`) : ""))));
  }
  box.append(text);
  if (sources.childNodes.length) box.append(sources);
  box.append(drawTrace(r));
  return box;
}

/* ---- The steps behind an answer ---- */

function drawTrace(r) {
  const asked = r.trace.filter(s => s.model);
  const cost = asked.reduce((sum, s) => { const [i, o] = PRICE[s.model] || [0, 0]; return sum + (s.tokens[0] * i + s.tokens[1] * o) / 1e6; }, 0);
  const tokens = r.usage.input_tokens + r.usage.output_tokens;
  const list = el("ol", "trace", ...r.trace.map(drawStep));
  const models = [...new Set(asked.map(s => s.model))].join(", ");
  return fold(`How it got there: ${r.trace.length} steps, ${(r.ms / 1000).toFixed(1)} s` + (tokens ? `, ${tokens.toLocaleString("en-IN")} tokens, $${cost.toFixed(4)}` : ""),
    models ? el("p", "empty", `Model: ${models}. The price is what the paid plan would cost.`) : null, list);
}

function drawStep(s) {
  const {title, detail, stop} = explain(s);
  const {step, ms, ...rest} = s;
  return el("li", stop ? "stop" : "", el("div", "head", title, el("span", "", ms === undefined ? "code" : ms < 1 ? "under 1 ms" : `${ms.toLocaleString("en-IN")} ms`)),
    ...[detail].flat().filter(Boolean), fold("JSON", el("pre", "", JSON.stringify(rest, null, 1))));
}

function explain(s) {
  const line = text => el("div", "", text), out = s.result || {}, order = s.args?.order_id || "";
  if (s.step === "model") {
    const skipped = s.not_used ? line("Not available: " + s.not_used.join("; ")) : null;
    if (s.error) return {title: "Model not available", detail: line(s.error), stop: true};
    return {title: s.calls.length ? "Model asks for " + s.calls.join(", ") : "Model writes an answer", detail: skipped};
  }
  if (s.step === "answer check") return s.problems.length
    ? {title: "Answer check: sent back", detail: s.problems.map(line), stop: true}
    : {title: "Answer check: passed", detail: line("Every citation and number is in the evidence.")};
  if (out.error) return {title: `${s.step} ${order}`, detail: line(out.error), stop: true};
  if (s.step === "search_policy") {
    const rows = out.sections.map(h => el("tr", "", el("td", "id", h.id), el("td", "", `${h.document}: ${h.section}`), el("td", "num", h.score.toFixed(2))));
    return {title: "search_policy", detail: [line(`"${s.args.query}"`), rows.length ? el("table", "hits", el("tbody", "", ...rows)) : line("Nothing found.")]};
  }
  if (s.step === "escalate") return {title: "escalate", detail: line(`Ticket ${out.ticket} for ${out.team}: ${s.args.summary}`)};
  const note = out.untrusted_customer_text ? line(`Customer text, kept apart as untrusted: "${out.untrusted_customer_text}"`) : null;
  const decision = out.outcome ? line(`${out.outcome}. ${out.explanation}${out.outcome === "eligible" && out.refund_amount ? ` Refund: ${out.refund_amount}.` : ""}`) : null;
  return {title: `${s.step} ${order}`, detail: [decision, note]};
}

/* ---- Refund: ask, run, show the result ---- */

function triesList(text) {      // "stop shipment: ok on try 1; refund: try 1 failed (...)"
  return el("ol", "tries", ...text.replace(/\.$/, "").split("; ").map(t => el("li", / failed/.test(t) ? "failed" : / ok on /.test(t) ? "" : "info", t)));
}

// Short here. The refund pane shows every step.
function drawResult({done, key}) {
  const [tone, name, title] = VERDICT[done.status];
  const box = el("div", "msg event " + tone, el("strong", "", icon(name), ` ${done.order_id}: ${title}`), el("div", "", outcome(done.result, title)),
    button("See each step", () => { loadRecords(key); view("refund"); }));
  if (done.status === "done") box.append(button("Send the same confirmation again", () => repeat(key, done.order_id)));
  return box;
}

async function repeat(key, order) {
  if (busy) return;
  await work("Sending the same key a second time", async () => {
    await api(`/api/actions/${key}/approve`, {chaos: $("chaos").checked});
    const s = await refresh(order), rows = s.refunds.filter(r => r.order_id === order).length;
    tell(`Same key, same result: nothing was paid again. ${order} has ${rows} refund. Payments sent in this demo: ${s.payments}.`, "good");
  });
}

function ask(action) {
  const o = orders.find(o => o.id === action.order_id);
  const sum = money(action.amount_paise), note = o.customer_notes;
  $("dialogTitle").textContent = `Refund order ${action.order_id}?`;
  $("dialogSum").textContent = sum;
  const parts = [[o.item, money(o.item_paise)], ["Shipping fee", action.shipping_paise ? "+ " + money(action.shipping_paise) : "not refunded"]];
  if (action.fee_paise) parts.push(["Restocking fee", "\u2212 " + money(action.fee_paise)]);
  $("dialogParts").replaceChildren(...parts.flatMap(([k, v]) => [el("dt", "", k), el("dd", "", v)]));
  const facts = [
    ["Goes to", `${o.customer}, by ${action.payment_method}, the way the order was paid. Nobody else can get it.`],
    ["Why", `${action.explanation} [${action.rules.join(", ")}]`],
    ["Your click", (action.stops_shipment ? "stops the shipment, then sends the money once." : "sends the money once.") + " A sent refund cannot be called back."],
    ["If it fails", "the app undoes it or locks the order, and a person gets a ticket."],
  ];
  if (note) facts.push(["Ignored", `the customer note: "${note}"`]);
  $("dialogFacts").replaceChildren(...facts.flatMap(([k, v]) => [el("dt", "", k), el("dd", "", v)]));
  $("dialogKey").textContent = "Key against double payment: " + action.idempotency_key;
  $("yes").textContent = "Confirm " + sum;
  $("dialog").dataset.key = action.idempotency_key;
  $("dialog").returnValue = "";
  return new Promise(done => {
    let choice = false;
    $("yes").onclick = () => { choice = true; $("dialog").close(); };
    $("no").onclick = () => $("dialog").close();
    $("dialog").onclose = () => done($("dialog").returnValue === "gone" ? null : choice);
    $("dialog").showModal();
  });
}

// The action carries its own key, so pressing twice or sending it twice cannot pay twice.
async function decide(action) {
  const key = action.idempotency_key, yes = await ask(action);
  if (yes === null) return void await catchUp(log => log.some(e => e.key === key), 5);     // another tab has already decided
  let askAgain = false;
  await work(yes ? "Refund is running. A failed step is tried up to 3 times" : "Saving your decision", async () => {
    let running = yes;
    const watch = (async () => { while (running) { await refresh(action.order_id).catch(() => {}); await pause(400); } })();     // the page follows each step
    if (yes) view("refund");
    try {
      const done = await api(`/api/actions/${key}/${yes ? "approve" : "reject"}`, {chaos: $("chaos").checked});
      if (done.status === "executing") throw new Error("another tab was faster");
      // The page may have it from the log already, so it is drawn from there. A replaced request is not in the log.
      if (done.status === "replaced" || !await catchUp(log => log.some(e => e.key === key), 3)) { draw({type: "result", done, key}); drawn--; }
    } catch (e) {
      if (e.status === 404) tell(e.message, "bad"); else askAgain = await settle(key);
    }
    running = false;
    await watch;
    await refresh(action.order_id);
  });
  if (askAgain) await decide(action);
}

// The reply to a click is missing. The server knows if the click arrived and how it ended. True: ask again.
async function settle(key) {
  await catchUp(() => true);          // wait until the server answers
  if ((await refresh()).actions.some(a => a.idempotency_key === key)) {
    tell("Your click did not reach the server. Nothing was paid.", "bad");
    return true;
  }
  if (!await catchUp(log => log.some(e => e.key === key))) tell("The result is not known yet. Look at the orders and tickets.", "bad");
  return false;
}

/* ---- The tables ---- */

function fill(table, heads, rows) {
  table.replaceChildren(el("thead", "", el("tr", "", ...heads.map(([h, cls]) => el("th", cls || "", h)))),
    el("tbody", "", ...rows.map(({cells, cls}) => el("tr", cls || "", ...cells.map((c, i) => el("td", heads[i][1] || "", ...[c].flat()))))));
}

async function refresh(current) {
  const s = await api("/api/state");
  if (session && session !== s.session) {
    if (drawn) drawn = s.entries;       // on a page that shows nothing yet, the new conversation is still to be drawn
    tell("This demo was started again, in another tab or by the server. All data is back to the start, so messages above may not match the tables.", "bad");
  }
  session = s.session;
  sessionStorage.setItem("session", session);
  await loadRecords();
  drawTables(s, current);
  return s;
}

function drawTables(s, current) {
  orders = s.orders;
  $("loading").hidden = true;
  const small = (text, cls) => el("small", cls, text), words = t => t.replaceAll("_", " ");
  fill($("orders"), [["Order and customer", "id"], ["Item and price"], ["Status"]], orders.map(o => {
    const [tone, name] = STATUS[o.status];
    return {cls: o.id === current ? "current" : "", cells: [[o.id, small(`${o.customer}, ${o.tier}`)],
      [o.item, small(money(o.item_paise), "nowrap"), o.customer_notes ? small("Customer note: " + o.customer_notes, "note") : null].filter(Boolean),
      [el("span", "state " + tone, icon(name), words(o.status)), o.shipment === "stopped" ? small("shipment stopped") : ""]]};
  }));
  fill($("refunds"), [["Order", "id"], ["Amount", "num"]],
    s.refunds.map(r => ({cls: r.order_id === current ? "current" : "", cells: [[r.order_id, small(day(r.created_on))], money(r.amount_paise)]})));
  $("payments").textContent = `sent in this demo: ${s.payments}`;
  $("ticketCount").textContent = $("ticketTab").textContent = s.tickets.length || "";
  $("tickets").replaceChildren(...s.tickets.length ? s.tickets.map(drawTicket) : [el("p", "empty", "None yet. The agent opens one when a person is needed.")]);
  const row = $("orders").querySelector(".current");
  if (row) row.closest(".scroll").scrollTop = row.offsetTop - row.closest("table").tHead.offsetHeight;
}

function drawTicket(t) {
  const [what, steps] = t.summary.split(/ (?=stop shipment:|refund:|the server stopped)(.*)/s);
  return el("div", "ticket", el("strong", "", `No. ${t.id}, ${t.team}${t.order_id ? ", " + t.order_id : ""}`), el("div", "", what),
    steps ? fold("What was tried", triesList(steps)) : null);
}

/* ---- Sending ---- */

async function work(label, job) {
  busy = true;
  document.querySelectorAll("#send, #cards button, #chips button, #reset, #chat .event button").forEach(b => b.disabled = true);
  const seconds = el("span", ""), wait = el("div", "msg event", el("span", "", label), seconds, el("span", "dots")), start = Date.now();
  seconds.ariaHidden = "true";
  $("welcome").hidden = true;
  view("chat");
  $("log").append(wait);
  $("log").scrollTop = $("log").scrollHeight;
  const clock = setInterval(() => {
    const t = Math.round((Date.now() - start) / 1000);
    seconds.textContent = `, ${t} s${t >= 20 && !waking ? ". The model is busy, a backup or the rules will answer" : ""}`;
  }, 1000);
  try {
    await job();
  } catch (e) {
    tell(e.message, "bad");
    return false;
  } finally {
    clearInterval(clock);
    wait.remove();
    busy = false;
    document.querySelectorAll("button:disabled").forEach(b => b.disabled = false);
  }
  return true;
}

async function send(text) {
  text = text.trim();
  if (busy || !text) return;
  $("text").value = "";
  if (!started && !await work(`"${text}" goes out as soon as the server is up`, () => starting)) return void ($("text").value ||= text);
  draw({type: "user", text});
  let state;
  const order = (text.match(/OL-\d{4}/i) || [""])[0].toUpperCase(), before = drawn;
  const ok = await work("Reading the policies and the order", async () => {
    try {
      draw({type: "answer", reply: await api("/api/chat", {message: text})});
    } catch (e) {
      const log = await api("/api/log").catch(() => []);
      if (e.status || log.length < before) { drawn = log.length; throw e; }     // it never arrived, or it was refused
      if (!await catchUp(log => log.length > before)) throw e;                  // the reply was lost on the way
    }
    state = await refresh(order);
  });
  if (!ok) $("text").value ||= text;
  if (state?.actions.length) await decide(state.actions.at(-1));
  if (matchMedia("(pointer:fine)").matches) $("text").focus({preventScroll: true});
}

function view(name) {       // on a phone only one of the four views is on the screen
  document.body.dataset.view = name;
  for (const tab of $("tabs").children) tab.ariaCurrent = tab.dataset.to === name ? "true" : null;
}
for (const tab of $("tabs").children) tab.onclick = () => view(tab.dataset.to);
view("chat");

function showChaos() {
  $("chaosText").textContent = $("chaos").checked ? "on" : "off";
  $("chaosNote").hidden = !$("chaos").checked;
  sessionStorage.setItem("chaos", $("chaos").checked ? "1" : "");
}
function start(message, chaos) {
  if (busy) return;
  if (chaos) { $("chaos").checked = true; showChaos(); }
  send(message);
}

for (const [label, about, message, chaos] of CASES) {
  const card = button("", () => start(message, chaos));
  card.append(el("strong", "", label, chaos ? el("em", "", "turns Chaos on") : null), el("span", "", about));
  $("cards").append(card);
  $("chips").append(button(label, () => start(message, chaos)));
}
// A second tab may have gone on with the conversation: draw what is missing here.
window.addEventListener("focus", async () => {
  const log = busy ? null : await api("/api/log").catch(() => null);
  if (busy || !log || log.length <= drawn && !$("dialog").open) return;
  log.slice(drawn).forEach(draw);
  const state = await refresh().catch(() => null);
  if (state && $("dialog").open && !state.actions.some(a => a.idempotency_key === $("dialog").dataset.key)) $("dialog").close("gone");
});

$("chaos").onchange = showChaos;
$("form").onsubmit = e => { e.preventDefault(); send($("text").value); };
$("reset").onclick = async () => {
  try { await api("/api/reset", {}); sessionStorage.clear(); location.reload(); } catch (e) { tell(e.message, "bad"); }
};

$("chaos").checked = sessionStorage.getItem("chaos") === "1";
showChaos();

let started = false;    // the conversation on the server is known and on the page
const starting = (async () => {
  session = sessionStorage.getItem("session");
  // Every new visitor starts with the same data, so the tables need not wait for the server.
  fetch("/static/start.json").then(r => r.json()).then(async start => {
    if (session) await pause(1500);         // this tab has its own data, which comes in a moment if the server is awake
    if (started || orders.length) return;
    policies = start.policies;
    drawTables(start.state);
  }).catch(() => {});
  policies = await api("/api/policies");
  const state = await refresh(), log = await api("/api/log");
  log.slice(drawn).forEach(draw);
  started = true;
  return {state, log};
})();

(async () => {
  try {
    let {state, log} = await starting;
    if (busy) return;       // a message was waiting for the server, it goes first
    // The page was closed or reloaded while the server was still working.
    if (log.at(-1)?.type === "user") await work("The server is still working on this message", () => catchUp(l => l.at(-1).type !== "user"));
    if (state.running.length) await work("Refund is running", () => settle(state.running[0].idempotency_key));
    if (log.length) state = await refresh();
    if (state.actions.length) await decide(state.actions.at(-1));
  } catch (e) { $("loading").hidden = false; $("loading").textContent = e.message; }
})();
