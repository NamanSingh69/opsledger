"use strict";
/* The refund pane: one refund as a timeline. It draws the audit rows of the server and keeps no state of its own. */

const ICONS = {check: "M5 12.5l4.5 4.5L19 7.5", cross: "M6.5 6.5l11 11M17.5 6.5l-11 11", undo: "M9 6L4.5 10.5 9 15M5 10.5h9a4.5 4.5 0 010 9h-3",
  truck: "M3 7h11v9H3zM14 10h4l3 3v3h-7M7 19a1.5 1.5 0 100-.1M17 19a1.5 1.5 0 100-.1", clock: "M12 4a8 8 0 100 16 8 8 0 000-16M12 8v4.5l3 2",
  lock: "M8 11V8.5a4 4 0 018 0V11M5.5 11h13v9h-13z", ticket: "M4 7h16v3.5a1.8 1.8 0 000 3.5V17H4v-3a1.8 1.8 0 000-3.5z",
  rules: "M6 4h9l3 3v13H6zM9 11h6M9 15h6", ask: "M4 5h16v11H10l-4 4v-4H4z", money: "M3 7h18v10H3zM12 9.5a2.5 2.5 0 100 5 2.5 2.5 0 000-5"};
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg"), path = document.createElementNS(svg.namespaceURI, "path");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "ic");
  svg.setAttribute("aria-hidden", "true");
  path.setAttribute("d", ICONS[name]);
  svg.append(path);
  return svg;
}

// Status of the refund -> colour, icon, headline.
const VERDICT = {pending: ["wait", "clock", "Waiting for your click"], executing: ["move", "clock", "Running"], done: ["good", "check", "Paid once"],
  undone: ["wait", "undo", "No money was sent"], needs_review: ["bad", "lock", "Locked for a person"], rejected: ["plain", "cross", "Not confirmed, not paid"],
  refused: ["bad", "cross", "Refused, not paid"], replaced: ["plain", "undo", "Replaced, not paid"]};

// Step in the audit rows -> icon, headline when it worked, headline when it failed. "back" steps undo something.
const STEP = {
  "prepared": ["rules", "Prepared"], "confirmed": ["check", "Confirmed"],
  "stop shipment": ["truck", "Shipment stopped", "Shipment not stopped"], "refund": ["money", "Paid", "Payment failed"],
  "ask the provider": ["ask", "Provider asked", "Provider does not answer", "back"], "answer of the provider": ["lock", "Answer of the provider", "", "back"],
  "restore shipment": ["truck", "Shipment moving again", "Shipment still stopped", "back"], "writing the refund": ["rules", "", "Booking failed"], "database": ["rules", "", "Database failed"],
  "server": ["cross", "", "Server stopped"], "ticket": ["ticket", "Ticket opened"],
};

// "OL-1017 ... No money was sent. The shipment ..." -> what the headline does not say yet.
const outcome = (result, title) => result.split(" Steps: ")[0].replace(title + ". ", "");

// Tries of one step in one row: x 1, 0.4 s, x 2, 0.8 s, ok 3. Under it, what went wrong.
function drawTries(tries) {
  const row = el("div", "tries"), errors = new Set();
  for (const [i, t] of tries.entries()) {
    const [, error, pause] = t.note.match(/failed \((.*)\)(?:, next try after (.*))?/) || [];
    row.append(el("span", t.outcome === "failed" ? "no" : "yes", icon(t.outcome === "failed" ? "cross" : "check"), `try ${i + 1}`));
    if (pause) row.append(el("i", "", `wait ${pause}`));
    if (error) errors.add(error);
  }
  return [row, el("small", "", [...errors].join("; "))];
}

function drawTimeline(record) {
  const rows = record.audit.filter(r => r.step !== "finished"), list = el("ol", "timeline");
  const start = (rows.find(r => r.step === "confirmed") || rows[0])?.at;
  let last = "";
  for (const [i, r] of rows.entries()) {
    if (rows[i + 1]?.step === r.step) continue;             // tries of one step are one point on the line
    const tries = rows.filter(x => x.step === r.step), [name, ok, failed, back] = STEP[r.step];
    const trying = r.outcome === "failed" && r.note.includes("next try");
    const detail = r.note.includes("try ") && (tries.length > 1 || r.outcome === "failed") ? drawTries(tries) : [el("small", "", r.note)];
    const time = r.at > start ? `+${(r.at - start).toFixed(1)} s` : "";
    list.append(el("li", [trying ? "now" : r.outcome, r.step === "refund" && r.outcome === "ok" && "paid", back].filter(Boolean).join(" "), el("span", "dot", icon(r.outcome === "failed" && !trying ? "cross" : name)),
      el("div", "", el("b", "", trying ? "Trying again" : r.outcome === "failed" ? failed : ok), ...detail),
      el("time", "", time === last ? "" : time)));
    last = time;
  }
  // What comes next, as long as nothing has been decided.
  if (record.status === "pending") for (const [name, text, small] of [["check", "Your click", "nothing happens before it"],
    ...(record.stops_shipment ? [["truck", "Stop the shipment", "it is not delivered yet"]] : []), ["money", "Pay once", "up to 3 tries with the same key"]])
    list.append(el("li", "next", el("span", "dot", icon(name)), el("div", "", el("b", "", text), el("small", "", small)), el("time")));
  return list;
}

let records = [], shown = null;      // the refunds of this conversation as the server has them, oldest first; the key of the one on the screen

async function loadRecords(show) {
  const list = await api("/api/actions");
  if (show) shown = show;
  else if (list.at(-1)?.key !== records.at(-1)?.key) shown = list.at(-1)?.key;      // a new one comes to the front
  else if (JSON.stringify(list) === JSON.stringify(records)) return;
  records = list;
  const r = records.find(r => r.key === shown), [tone, name, title] = VERDICT[r?.status] || [];
  $("noRecord").hidden = !!r;
  if (!r) return $("record").replaceChildren();
  const others = records.filter(x => x !== r).reverse();
  $("record").replaceChildren(
    el("div", "verdict " + tone, icon(name), el("div", "", el("strong", "", title), el("p", "", el("b", "", r.order_id), `, ${money(r.amount_paise)}`),
      r.result ? el("p", "", outcome(r.result, title)) : null)),
    drawTimeline(r),
    fold("JSON of these steps", el("pre", "", JSON.stringify(r.audit, null, 1))),
    ...(others.length ? [el("h3", "", "Other refunds in this conversation"), ...others.map(x => {
      const b = button(el("b", "", x.order_id), () => loadRecords(x.key), "other"), [tone, name, title] = VERDICT[x.status];
      b.append(el("span", "", money(x.amount_paise)), el("span", "state " + tone, icon(name), title));
      return b;
    })] : []));
}
