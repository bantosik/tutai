"""HTML for the /inbox web console.

Generic by design: the page knows nothing about individual skills. It
renders whatever `/inbox/items` returns — skill badge, source snippet,
response — so any future skill that declares `output: inbox` shows up
here with zero UI changes. The single format-aware nicety: a response
that parses as a JSON array of {front, back, ...} objects is rendered
as flashcard rows and becomes exportable as Anki-importable TSV.

Served by server.py's /inbox endpoint; kept in its own module the same
way registers_ui.py is (server.py is long enough already).
"""

INBOX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>LocalAI inbox</title>
<style>
  :root { color-scheme: light dark; }
  body { font: 14px/1.5 -apple-system, system-ui, sans-serif;
         max-width: 900px; margin: 24px auto; padding: 0 16px; }
  h1 { font-size: 18px; margin: 0 0 8px; }
  .toolbar { display: flex; gap: 8px; align-items: center; margin-bottom: 16px;
             padding-bottom: 12px; border-bottom: 1px solid #8884; flex-wrap: wrap; }
  button { font: inherit; padding: 6px 12px; cursor: pointer;
           border: 1px solid #8888; border-radius: 6px; background: #fff2; }
  button.primary { background: #4a90e2; color: white; border-color: #4a90e2; }
  button:disabled { opacity: 0.4; cursor: not-allowed; }
  select { font: inherit; padding: 5px 8px; border: 1px solid #8888;
           border-radius: 6px; background: #fff2; }
  .tabs { display: flex; gap: 2px; }
  .tabs button { border-radius: 0; border-right-width: 0; }
  .tabs button:first-child { border-radius: 6px 0 0 6px; }
  .tabs button:last-child  { border-radius: 0 6px 6px 0; border-right-width: 1px; }
  .tabs button.active { background: #4a90e2; color: white; border-color: #4a90e2; }
  .row { border: 1px solid #8884; border-radius: 8px; padding: 12px;
         margin-bottom: 10px; }
  .row.done     { border-left: 3px solid #5fb364; opacity: 0.75; }
  .row.archived { opacity: 0.5; }
  .row.starred  { border-left: 3px solid #f0c040; }
  .meta { font-size: 12px; color: #888; margin-bottom: 6px; display: flex;
          gap: 12px; flex-wrap: wrap; align-items: center; }
  .badge { display: inline-block; padding: 1px 6px; border-radius: 3px;
           font-size: 11px; background: #8883; }
  .badge.exported { background: #5fb36433; color: #4a8f50; }
  .snippet { font-size: 12px; color: #888; margin: 4px 0; }
  .snippet summary { cursor: pointer; }
  .snippet blockquote { margin: 4px 0 4px 8px; padding-left: 8px;
                        border-left: 2px solid #8886; white-space: pre-wrap; }
  .response { margin: 6px 0; white-space: pre-wrap; }
  .cards { border-collapse: collapse; margin: 6px 0; width: 100%; }
  .cards td { border: 1px solid #8884; padding: 6px 10px; vertical-align: top; }
  .cards td.front { font-weight: 600; width: 40%; }
  .cards .extra { font-size: 12px; color: #888; margin-top: 2px; }
  .cards [contenteditable="true"] { outline: 1px dashed #4a90e2; border-radius: 3px;
                                    padding: 1px 4px; }
  .cards .extra[contenteditable="true"]:empty::before { content: "example…";
                                                        color: #8886; }
  .actions { display: flex; gap: 6px; margin-top: 8px; align-items: center; }
  .actions .spacer { flex: 1; }
  .empty { color: #888; text-align: center; padding: 32px 0; }
</style>
</head>
<body>
  <h1>LocalAI inbox</h1>
  <div class="toolbar">
    <div class="tabs" id="tabs">
      <button data-status="new" class="active" onclick="setTab('new')">New</button>
      <button data-status="done" onclick="setTab('done')">Done</button>
      <button data-status="archived" onclick="setTab('archived')">Archived</button>
      <button data-status="all" onclick="setTab('all')">All</button>
    </div>
    <select id="skillFilter" onchange="render()"></select>
    <span id="stat"></span>
    <span style="flex:1"></span>
    <button onclick="load(true)">Refresh</button>
    <label style="font-size:12px; display:flex; gap:4px; align-items:center">
      <input type="checkbox" id="inclExported" onchange="render()"> incl. exported
    </label>
    <button id="ankiBtn" onclick="exportAnki()">Export Anki TSV</button>
  </div>
  <div id="list"></div>

<script>
let ITEMS = [];
let TAB = "new";
let EDITING = null;       // id of the item whose cards are being edited
const OPEN = new Set();   // ids with their source snippet expanded
let LAST_RAW = null;      // last /inbox/items body, to skip no-op renders

async function load(force = false) {
  if (EDITING) return;    // never let the poll clobber an open editor
  const r = await fetch("/inbox/items");
  const raw = await r.text();
  // The 5s poll usually returns identical data — skip the re-render so
  // expanded snippets, text selection etc. survive between polls.
  if (!force && raw === LAST_RAW) return;
  LAST_RAW = raw;
  ITEMS = JSON.parse(raw);
  // Rebuild skill filter, preserving selection. "all" sentinel first.
  const sel = document.getElementById("skillFilter");
  const prev = sel.value || "all";
  const skills = [...new Set(ITEMS.map(i => i.skill))].sort();
  sel.innerHTML = '<option value="all">all skills</option>' +
    skills.map(s => `<option value="${s}">${s}</option>`).join("");
  sel.value = skills.includes(prev) ? prev : "all";
  render();
}

function setTab(t) {
  TAB = t;
  document.querySelectorAll("#tabs button").forEach(b =>
    b.classList.toggle("active", b.dataset.status === t));
  render();
}

function visible() {
  const skill = document.getElementById("skillFilter").value || "all";
  return ITEMS.filter(i =>
    (TAB === "all" || i.status === TAB) &&
    (skill === "all" || i.skill === skill));
}

// A response that parses as a JSON array of objects with front+back keys
// renders as flashcard rows (and feeds the Anki export). Anything else
// is shown as plain pre-wrapped text — the generic fallback.
function parseCards(response) {
  try {
    const v = JSON.parse(response);
    if (Array.isArray(v) && v.length &&
        v.every(c => c && typeof c === "object" && "front" in c && "back" in c))
      return v;
  } catch (e) {}
  return null;
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"]/g,
    c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
}

// What "Export Anki TSV" will take: flashcard-shaped items only,
// independent of the current tab/skill filters. By default items already
// stamped `exported` are skipped (so each export is the new cards since
// the last one); "incl. exported" rebuilds the full deck instead.
// Archived items only ever export in full-deck mode.
function exportScope() {
  const all = document.getElementById("inclExported").checked;
  return ITEMS.filter(i => parseCards(i.response) &&
    (all || (!i.exported && i.status !== "archived")));
}

function render() {
  const items = visible();
  document.getElementById("stat").textContent =
    `${items.length} item(s)`;
  const pending = exportScope();
  const nCards = pending.reduce((n, i) => n + parseCards(i.response).length, 0);
  const btn = document.getElementById("ankiBtn");
  btn.disabled = !nCards;
  btn.textContent = `Export Anki TSV (${nCards})`;
  const list = document.getElementById("list");
  if (!items.length) {
    list.innerHTML = '<div class="empty">Nothing here. Copy a snippet, say a command, keep reading.</div>';
    return;
  }
  list.innerHTML = items.map(i => {
    const cards = parseCards(i.response);
    const editing = EDITING === i.id;
    const ce = editing ? ' contenteditable="true"' : "";
    const body = cards
      ? `<table class="cards" data-id="${i.id}">` + cards.map(c =>
          `<tr><td class="front" data-f="front"${ce}>${esc(c.front)}</td><td>` +
          `<div data-f="back"${ce}>${esc(c.back)}</div>` +
          (c.example || editing
            ? `<div class="extra" data-f="example"${ce}>${esc(c.example ?? "")}</div>` : "") +
          `</td></tr>`).join("") + `</table>`
      : `<div class="response">${esc(i.response)}</div>`;
    const when = new Date(i.ts).toLocaleString();
    return `
    <div class="row ${i.status}${i.starred ? " starred" : ""}">
      <div class="meta">
        <span class="badge">${esc(i.skill)}</span>
        ${i.exported ? `<span class="badge exported" title="exported ${new Date(i.exported).toLocaleString()}">Anki ✓</span>` : ""}
        <span>${when}</span>
        ${i.transcript ? `<span>„${esc(i.transcript)}”</span>` : ""}
      </div>
      ${i.snippet ? `<details class="snippet"${OPEN.has(i.id) ? " open" : ""} ontoggle="toggleSnip('${i.id}', this.open)"><summary>source snippet (${i.snippet.length} chars)</summary><blockquote>${esc(i.snippet)}</blockquote></details>` : ""}
      ${body}
      <div class="actions">
        ${i.status === "new"
          ? `<button onclick="patch('${i.id}',{status:'done'})">✓ Done</button>`
          : `<button onclick="patch('${i.id}',{status:'new'})">↩ New</button>`}
        <button onclick="patch('${i.id}',{starred:${!i.starred}})">${i.starred ? "★" : "☆"}</button>
        <button onclick="copyResp('${i.id}')">Copy</button>
        ${cards ? (editing
          ? `<button class="primary" onclick="saveCards('${i.id}')">Save</button>
             <button onclick="cancelEdit()">Cancel</button>`
          : `<button onclick="startEdit('${i.id}')">Edit</button>`) : ""}
        <span class="spacer"></span>
        ${i.status !== "archived"
          ? `<button onclick="patch('${i.id}',{status:'archived'})">Archive</button>` : ""}
        <button onclick="del('${i.id}')">Delete</button>
      </div>
    </div>`;
  }).join("");
}

async function patch(id, changes) {
  await fetch("/inbox/update", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({id, ...changes}),
  });
  load();
}

async function del(id) {
  if (!confirm("Delete this item?")) return;
  await fetch("/inbox/delete", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({id}),
  });
  load();
}

async function copyResp(id) {
  const item = ITEMS.find(i => i.id === id);
  if (item) await navigator.clipboard.writeText(item.response);
}

function toggleSnip(id, isOpen) {
  isOpen ? OPEN.add(id) : OPEN.delete(id);
}

// ── inline card editing ──────────────────────────────────────────────
// Edit turns every card cell contenteditable; Save reassembles the JSON
// array from the DOM (preserving any extra keys the skill emitted) and
// PATCHes it back. Emptying both front and back drops that card.
// Editing clears the `exported` stamp — a corrected card should go out
// with the next export again.

function startEdit(id) { EDITING = id; render(); }

function cancelEdit() { EDITING = null; render(); }

async function saveCards(id) {
  const item = ITEMS.find(i => i.id === id);
  const orig = parseCards(item.response) || [];
  const tbl = document.querySelector(`.cards[data-id="${id}"]`);
  const cards = [...tbl.rows].map((tr, n) => {
    const get = f => {
      const el = tr.querySelector(`[data-f="${f}"]`);
      return el ? el.innerText.trim() : "";
    };
    const c = {...orig[n], front: get("front"), back: get("back")};
    const ex = get("example");
    if (ex) c.example = ex; else delete c.example;
    return c;
  }).filter(c => c.front || c.back);
  EDITING = null;
  await patch(id, {response: JSON.stringify(cards), exported: ""});
}

// Exports exportScope() (see above), stamps the included items as
// exported, and reloads — so the next click naturally picks up only
// cards that arrived since. Duplicate fronts within a batch collapse to
// the first occurrence (same snippet flashcarded twice).
async function exportAnki() {
  const items = exportScope();
  const rows = [], seen = new Set();
  for (const i of items) {
    for (const c of parseCards(i.response)) {
      const key = String(c.front ?? "").trim().toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      const extra = c.example ? `<br><i>${c.example}</i>` : "";
      rows.push([c.front, c.back + extra, i.skill]
        .map(f => String(f ?? "").replace(/\\t/g, " ").replace(/\\n/g, "<br>"))
        .join("\\t"));
    }
  }
  if (!rows.length) return;
  const blob = new Blob([rows.join("\\n") + "\\n"], {type: "text/tab-separated-values"});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `anki-${new Date().toISOString().slice(0, 10)}.tsv`;
  a.click();
  URL.revokeObjectURL(a.href);
  await fetch("/inbox/mark-exported", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ids: items.map(i => i.id)}),
  });
  load();
}

load();
setInterval(load, 5000);   // results arrive while the user keeps reading
</script>
</body>
</html>
"""
