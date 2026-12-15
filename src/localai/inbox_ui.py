"""HTML for the /inbox web console.

Generic by design: the page knows nothing about individual skills. It
renders whatever `/inbox/items` returns — skill badge, source snippet,
response — so any future skill that declares `output: inbox` shows up
here with zero UI changes. The single format-aware nicety: a response
that parses as a JSON array of {front, back, ...} objects is rendered
as flashcard rows and becomes exportable as Anki-importable TSV.

The `library` lane renders as a dense table — one line per item, click a
row to expand it — because the library is not swept, it is searched: you
arrive with a question, not to triage. Every other lane keeps the card
list, because those hold decisions and a decision needs its content
visible without a click. That split is why 119 ingested memos do not have
to make the surface worse.

Tabs are lanes (see inbox.VALID_LANES), rendered from whatever lanes
actually hold items — `library` and `triage` always, the rest only once
something is in them. So the run lanes appear by themselves when runs
start existing, with no change here. Read/unread is the dot in each
row's meta line, deliberately not a tab: "have I looked at this" is not
a position in the machine.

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
  .tabs .n { opacity: 0.6; margin-left: 4px; font-variant-numeric: tabular-nums; }
  .row { border: 1px solid #8884; border-radius: 8px; padding: 12px;
         margin-bottom: 10px; opacity: 0.72; }
  .row.unread   { border-left: 3px solid #4a90e2; opacity: 1; }
  .row.starred  { border-left: 3px solid #f0c040; }
  .dot { border: none; background: none; padding: 0; cursor: pointer;
         font-size: 13px; line-height: 1; color: #4a90e2; }
  .row:not(.unread) .dot { color: #8886; }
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
  .strip { display: flex; gap: 20px; flex-wrap: wrap; align-items: baseline;
           font-size: 12px; color: #888; margin: -6px 0 14px; }
  .strip .grp { display: flex; gap: 6px; align-items: baseline; }
  .strip .k { font-size: 10px; letter-spacing: 0.07em; text-transform: uppercase;
              opacity: 0.65; }
  .strip b { font-weight: 600; font-variant-numeric: tabular-nums; color: inherit; }
  .strip .bad { color: #d9534f; }
  .strip .more { cursor: pointer; text-decoration: underline dotted; }
  .detail { border: 1px solid #d9534f55; border-radius: 8px; padding: 10px 12px;
            margin-bottom: 14px; font-size: 12px; }
  .detail div { margin: 2px 0; }
  .detail .when { color: #888; margin-right: 6px; }
  input[type=search] { font: inherit; padding: 5px 8px; border: 1px solid #8888;
                       border-radius: 6px; background: #fff2; width: 200px; }
  table.lib { border-collapse: collapse; width: 100%; }
  table.lib tr.r { cursor: pointer; border-bottom: 1px solid #8882; }
  table.lib tr.r:hover td { background: #8881; }
  table.lib td { padding: 5px 8px 5px 0; vertical-align: baseline; }
  table.lib tr.r:not(.unread) { opacity: 0.6; }
  .c-dot { width: 14px; color: #4a90e2; font-size: 11px; }
  tr:not(.unread) .c-dot { color: #8886; }
  .c-src { width: 14px; color: #888; }
  .c-skill { width: 130px; font-size: 12px; color: #888; white-space: nowrap; }
  .c-when { width: 96px; font-size: 12px; color: #888; white-space: nowrap;
            font-variant-numeric: tabular-nums; }
  .c-prev { overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
            max-width: 0; }
  .c-stage { width: 1%; white-space: nowrap; }
  .stage { display: inline-block; padding: 0 5px; border-radius: 3px;
           font-size: 10px; background: #8882; color: #888; margin-left: 4px; }
  .stage.ok { background: #5fb36426; color: #4a8f50; }
  .stage.rejected, .stage.failed { background: #d9534f26; color: #d9534f; }
  .stage.offer { background: #4a90e226; color: #3b7bc4; }
  /* The chip in a row is the button — an offer nobody can find is not an
     offer. In the detail view it stays a label beside a real button. */
  td.c-stage .stage.offer { cursor: pointer; }
  td.c-stage .stage.offer:hover { background: #4a90e244; }
  .stage.offer.busy { opacity: .55; cursor: default; }
  /* Quieter than an offer, because overruling a classifier is a
     different act from taking up its suggestion. */
  .anyway-label { color: #aaa; font-size: 11px; text-transform: uppercase;
                  letter-spacing: .04em; }
  button.anyway { font-size: 11px; padding: 1px 6px; color: #777;
                  background: transparent; border: 1px solid #ddd; }
  button.anyway:hover:not(:disabled) { color: #333; border-color: #999; }
  .anyway-note { font-size: 11px; color: #888; margin-left: 4px; }
  a.jump { color: #3b7bc4; text-decoration: none; border-bottom: 1px dotted #9bc; }
  a.jump:hover { border-bottom-style: solid; }
  .gone { color: #b08; font-size: 11px; }
  .stage.jumpable { cursor: pointer; }
  .stage.jumpable:hover { filter: brightness(0.92); }
  /* Long enough to find the row after the scroll, short enough not to
     linger once you have. */
  .flash { animation: flash 1.2s ease-out; }
  @keyframes flash { from { background: #4a90e240; } to { background: transparent; } }
  .stages-detail { font-size: 12px; color: #888; margin: 6px 0; }
  .stages-detail code { font-size: 11px; }
  table.lib tr.x td { padding: 0 0 10px; }
</style>
</head>
<body>
  <h1>LocalAI inbox</h1>
  <div class="toolbar">
    <div class="tabs" id="tabs"></div>
    <select id="skillFilter" onchange="render()"></select>
    <input type="search" id="q" placeholder="search…" oninput="onSearch()">
    <span id="stat"></span>
    <span style="flex:1"></span>
    <button onclick="load(true)">Refresh</button>
    <label style="font-size:12px; display:flex; gap:4px; align-items:center">
      <input type="checkbox" id="inclExported" onchange="render()"> incl. exported
    </label>
    <button id="ankiBtn" onclick="exportAnki()">Export Anki TSV</button>
  </div>
  <div id="strip" class="strip"></div>
  <div id="detail" class="detail" hidden></div>
  <div id="list"></div>

<script>
let ITEMS = [];
let LANE = "library";
let SEARCH = "";
const EXPANDED = new Set();  // library rows opened by a click
// Lanes that get a tab even when empty: the two the user acts in. The
// rest (running/review/done/failed/lapsed) appear once populated.
const PINNED_LANES = ["library", "triage"];
let EDITING = null;       // id of the item whose cards are being edited
const OPEN = new Set();   // ids with their source snippet expanded
let LAST_RAW = null;      // last /inbox/items body, to skip no-op renders
let RUNS = [];            // /workflows/runs — in flight, plus the last few
let CATALOG = {};         // /workflows/catalog — each workflow's current prompt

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
  renderTabs();
  render();
}

// One tab per pinned lane plus any lane holding items, then "all". Counts
// are unread-per-lane, not total: a library of 200 read items should not
// look like 200 things demanding attention.
function renderTabs() {
  const total = {}, unread = {};
  for (const i of ITEMS) {
    total[i.lane] = (total[i.lane] || 0) + 1;
    if (!i.read) unread[i.lane] = (unread[i.lane] || 0) + 1;
  }
  // LANE itself is always included: selecting a lane that then empties
  // must not remove the tab you are standing on.
  const lanes = [...new Set([...PINNED_LANES, ...Object.keys(total).sort(),
                             ...(LANE === "all" ? [] : [LANE])])];
  document.getElementById("tabs").innerHTML =
    [...lanes, "all"].map(l => {
      const n = l === "all"
        ? ITEMS.filter(i => !i.read).length
        : (unread[l] || 0);
      return `<button data-lane="${l}" class="${l === LANE ? "active" : ""}" ` +
             `onclick="setLane('${l}')">${l}` +
             (n ? `<span class="n">${n}</span>` : "") + `</button>`;
    }).join("");
}

function setLane(l) {
  LANE = l;
  renderTabs();
  render();
}

// Search spans everything the item actually carries, the ingest metadata
// included — for a memo the only handle you remember may be roughly when
// you recorded it, which lives in the filename.
function haystack(i) {
  return [i.skill, i.response, i.transcript, i.snippet,
          (i.meta || {}).source].join(" ").toLowerCase();
}

function onSearch() {
  SEARCH = document.getElementById("q").value.trim().toLowerCase();
  render();
}

function visible() {
  const skill = document.getElementById("skillFilter").value || "all";
  return ITEMS.filter(i =>
    (LANE === "all" || i.lane === LANE) &&
    (skill === "all" || i.skill === skill) &&
    (!SEARCH || haystack(i).includes(SEARCH)))
    .sort((a, b) => String(whenOf(b)).localeCompare(String(whenOf(a))));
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
  return ITEMS.filter(i => parseCards(i.response) && (all || !i.exported));
}

function render() {
  const items = visible();
  const unread = items.filter(i => !i.read).length;
  document.getElementById("stat").textContent =
    `${items.length} item(s)` + (unread ? ` · ${unread} unread` : "");
  const pending = exportScope();
  const nCards = pending.reduce((n, i) => n + parseCards(i.response).length, 0);
  const btn = document.getElementById("ankiBtn");
  btn.disabled = !nCards;
  btn.textContent = `Export Anki TSV (${nCards})`;
  const list = document.getElementById("list");
  if (!items.length) {
    list.innerHTML = SEARCH
      ? `<div class="empty">No match for “${esc(SEARCH)}” in ${LANE}.</div>`
      : `<div class="empty">Nothing in ${LANE}.</div>`;
    return;
  }
  // The library is searched, not swept, so it gets one line per item and
  // expands on demand. Lanes holding decisions keep the card list.
  list.innerHTML = LANE === "library"
    ? tableHtml(items)
    : items.map(cardHtml).join("");
}

// One character of provenance: who put this here. Redundant today, when
// the skill badge already says `voice-memo` versus `en-flashcard` — it
// earns its column when agents start proposing items nobody asked for.
const SRC_GLYPH = {skill: "✱", memo: "◉", agent: "▷"};
const SRC_TITLE = {skill: "produced by a skill", memo: "ingested from outside",
                   agent: "proposed by an agent"};

// When the item happened.
//
// Not `ts` — for a backfill that is the same minute for all 110 of them.
// And not `source_mtime` either, which is the trap: the drop-folder mtime
// is when iCloud materialised the file, so recordings spanning two years
// all carry the day they happened to sync. Voice Memos puts the real time
// in the filename, which is why the workflow runner groups on it — and
// why this must agree, or the same memo reads as 2025 here and 2023 in
// the class note made from it.
const NAME_TS = /(\\d{4})(\\d{2})(\\d{2})[ _-](\\d{2})(\\d{2})(\\d{2})/;

function whenOf(i) {
  const meta = i.meta || {};
  const m = NAME_TS.exec(meta.source || "");
  if (m) return `${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:${m[6]}`;
  return meta.source_mtime || i.ts;
}

function shortDate(ts) {
  const d = new Date(ts);
  const p = n => String(n).padStart(2, "0");
  return `${p(d.getDate())}.${p(d.getMonth() + 1)}.${String(d.getFullYear()).slice(2)} ` +
         `${p(d.getHours())}:${p(d.getMinutes())}`;
}

// What has already been done to this item. `lane` cannot answer it: a
// memo a workflow consumed stays in `library`, because it is still a memo
// you may want to search.
// An item is not finished with a workflow because a stage record exists —
// it is finished *at that prompt*. `prompt_version` is derived from the
// skill body, so editing a prompt re-opens exactly the items it affects,
// and that is what the CLI selects on. A page that ignored it disagreed
// with the CLI about what was outstanding: 22 memos carried a class-note
// written at an older prompt, and every one of them read as done.
function openOffers(i) {
  const st = i.stages || {};
  return Object.keys(i.proposals || {}).sort().filter(n => {
    if (!(i.proposals[n] || {}).proposed) return false;
    const done = st[n];
    if (!done) return true;
    const now = (CATALOG[n] || {}).prompt_version;
    // Unknown catalogue (server still warming, workflow deleted) means we
    // cannot tell — say done rather than inviting a run we cannot justify.
    return !!now && done.prompt_version !== now;
  });
}

function offerLabel(i, n) {
  return (i.stages || {})[n] ? "Re-run" : "Run";
}

// A 32B generating a class note took 11m44s. With no elapsed time on
// screen that is indistinguishable from a freeze — which is exactly what
// it got reported as. Saying "running 4m12s" costs nothing and answers
// the only question a waiting person has.
function elapsed(run) {
  const ms = (run.finished ? new Date(run.finished) : new Date()) - new Date(run.started);
  const s = Math.max(0, Math.round(ms / 1000));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s`;
}

function stageChips(i) {
  const st = i.stages || {};
  const done = Object.keys(st).sort().map(name => {
    const r = st[name];
    const to = String(r.output || "").startsWith("inbox:") ? r.output.slice(6) : "";
    const go = to && linkedItem(to);
    return `<span class="stage ${esc(r.status)}${go ? " jumpable" : ""}" ` +
      `title="${esc(name)}: ${esc(r.status)}` +
      `${r.output ? " → " + esc(r.output) : ""}${go ? " (click to open)" : ""}"` +
      `${go ? ` onclick="event.stopPropagation();focusItem('${to}')"` : ""}>` +
      `${esc(name)}</span>`;
  }).join("");
  // The chip is the button. Burying the only way to take an offer behind
  // a row expand made a feature that exists invisible.
  const offers = openOffers(i).map(n => {
    const r = runFor(i.id, n);
    const busy = r && !r.finished;
    return `<span class="stage offer${busy ? " busy" : ""}" ` +
           `title="${busy ? "running " + elapsed(r) : esc(offerLabel(i, n)) + " " + esc(n)}" ` +
           `onclick="event.stopPropagation();runWorkflow('${i.id}','${esc(n)}')">` +
           `${esc(n)}${busy ? " " + esc(elapsed(r)) : " ▸"}</span>`;
  }).join("");
  return done + offers;
}

function stagesDetail(i) {
  const st = i.stages || {};
  const offers = openOffers(i);
  const names = Object.keys(st).sort();
  const anyManual = Object.keys(CATALOG).some(n => CATALOG[n].manual);
  if (!names.length && !offers.length && !anyManual &&
      !(i.derived_from || []).length) return "";
  const offerLines = offers.map(n => {
    const p = i.proposals[n] || {};
    const r = runFor(i.id, n);
    const busy = r && !r.finished;
    // What the run did, in the place the offer was. A run that wrote
    // nothing is not a failure: a reject pattern tripping is the reject
    // list working.
    const note = r ? (busy ? ` · <b>running ${esc(elapsed(r))}</b>`
                           : ` · <b>${esc(r.status)}</b> in ${esc(elapsed(r))}` +
                             (r.detail ? ` — ${esc(r.detail)}` : "")) : "";
    return `<span class="stage offer">${esc(n)}?</span> proposed` +
           (p.vault ? ` → <code>${esc(p.vault)}</code>` : "") +
           ` <button ${busy ? "disabled" : ""} ` +
           `onclick="runWorkflow('${i.id}', '${esc(n)}')">` +
           `${busy ? "Running…" : esc(offerLabel(i, n))}</button>` + note;
  });
  // Workflows a person may start past the proposal (config
  // workflows.manual). Deliberately a separate, quieter row: a
  // classifier said no and you are overruling it, which is a different
  // act from taking an offer, and the stage record will say so.
  const offered = new Set(offers);
  const manual = Object.keys(CATALOG).sort()
    .filter(n => CATALOG[n].manual && !offered.has(n))
    .map(n => {
      const r = runFor(i.id, n);
      const busy = r && !r.finished;
      return `<button class="anyway" ${busy ? "disabled" : ""} ` +
             `onclick="runWorkflow('${i.id}', '${esc(n)}')">${esc(n)}</button>` +
             (r ? `<span class="anyway-note">${busy ? "running " + esc(elapsed(r))
                                                    : esc(r.status) + " in " + esc(elapsed(r))}</span>` : "");
    });
  const manualLine = manual.length
    ? [`<span class="anyway-label">run anyway</span> ` + manual.join(" ")] : [];

  const done = names.map(n => {
    const r = st[n];
    const bits = [`<span class="stage ${esc(r.status)}">${esc(n)}</span>`];
    if (r.output) bits.push("→ " + outputHtml(r.output));
    // What it cost. Recorded on the item because the run registry knows
    // it and dies with the server, and the spread is wide: 8s to 704s.
    const cost = [];
    if (r.seconds != null) cost.push(fmtSeconds(r.seconds));
    if (r.chars != null) cost.push(`${r.chars} chars`);
    if (cost.length) bits.push(cost.join(", "));
    if (r.model) bits.push(esc(r.model));
    if (r.prompt_version) bits.push(`prompt <code>${esc(r.prompt_version)}</code>`);
    if (r.ts) bits.push(new Date(r.ts).toLocaleString());
    if (r.detail) bits.push(`— ${esc(r.detail)}`);
    return bits.join(" · ");
  });
  return `<div class="stages-detail">` +
         fromLines(i).concat(offerLines, manualLine, done).join("<br>") + `</div>`;
}

function fmtSeconds(s) {
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m${String(Math.round(s % 60)).padStart(2, "0")}s`;
}

// The other end of the edge. Without it a derived item is an orphan on
// the page: "key-points" with no way back to the memo it read.
function fromLines(i) {
  const from = (i.derived_from || []).map(id => {
    const target = linkedItem(id);
    return target
      ? `<a href="#" class="jump" onclick="event.preventDefault();focusItem('${id}')">` +
        `${esc(itemLabel(target))}</a>`
      : `<code>${esc(id)}</code> <span class="gone">(deleted)</span>`;
  });
  if (!from.length) return [];
  return [`<span class="anyway-label">from</span> ` + from.join(", ")];
}

function previewText(i) {
  const cards = parseCards(i.response);
  const raw = cards ? cards.map(c => c.front).join(" · ") : (i.response || "");
  return raw.replace(/\\s+/g, " ").trim();
}

// Both ends of the edge were already stored and neither was ever read:
// `stages[<workflow>].output` is "inbox:<id>", "<vault>:<path>" or
// "outbox:<label>/<file>", and
// `derived_from` on the produced item names what it came from. Written
// and discarded is how a link stops existing in practice.
function linkedItem(id) {
  return ITEMS.find(i => i.id === id) || null;
}

function itemLabel(i) {
  return `${i.skill} · ${previewText(i).slice(0, 60)}`;
}

// Jumping has to clear whatever is hiding the target, or the click looks
// broken: a derived item usually sits in a different lane from its
// source, and any active search or skill filter can exclude it.
function focusItem(id) {
  const target = linkedItem(id);
  if (!target) return;
  if (LANE !== "all" && target.lane !== LANE) LANE = target.lane;
  const sel = document.getElementById("skillFilter");
  if (sel.value !== "all" && sel.value !== target.skill) sel.value = "all";
  if (SEARCH && !haystack(target).includes(SEARCH)) {
    SEARCH = "";
    document.getElementById("q").value = "";
  }
  EXPANDED.add(id);
  renderTabs();
  render();
  const row = document.getElementById("i-" + id);
  if (row) {
    row.scrollIntoView({behavior: "smooth", block: "center"});
    row.classList.add("flash");
    setTimeout(() => row.classList.remove("flash"), 1200);
  }
}

// "inbox:<id>" is navigable; "<vault>:<path>" is a file on disk, so it is
// shown rather than linked — a browser cannot open it and pretending
// otherwise is worse than plain text.
function outputHtml(output) {
  const raw = String(output || "");
  if (!raw.startsWith("inbox:")) return `<code>${esc(raw)}</code>`;
  const id = raw.slice(6);
  const target = linkedItem(id);
  if (!target) return `<code>${esc(raw)}</code> <span class="gone">(deleted)</span>`;
  return `<a href="#" class="jump" onclick="event.preventDefault();focusItem('${id}')">` +
         `${esc(itemLabel(target))}</a>`;
}

function toggleRow(id) {
  EXPANDED.has(id) ? EXPANDED.delete(id) : EXPANDED.add(id);
  render();
}

function tableHtml(items) {
  return `<table class="lib">` + items.map(i => {
    const row = `<tr id="i-${i.id}" class="r${i.read ? "" : " unread"}" ` +
      `onclick="toggleRow('${i.id}')">` +
      `<td class="c-dot" title="${i.read ? "mark unread" : "mark read"}" ` +
      `onclick="event.stopPropagation();patch('${i.id}',{read:${!i.read}})">` +
      `${i.read ? "○" : "●"}</td>` +
      `<td class="c-src" title="${SRC_TITLE[i.source] || esc(i.source || "")}">` +
      `${SRC_GLYPH[i.source] || "·"}</td>` +
      `<td class="c-skill">${esc(i.skill)}</td>` +
      `<td class="c-when" title="added ${shortDate(i.ts)}">` +
      `${shortDate(whenOf(i))}</td>` +
      `<td class="c-prev">${esc(previewText(i).slice(0, 200))}</td>` +
      `<td class="c-stage">${stageChips(i)}</td></tr>`;
    // stopPropagation on the expanded cell: its buttons must not also
    // collapse the row out from under the click that hit them.
    return row + (EXPANDED.has(i.id)
      ? `<tr class="x"><td colspan="6" onclick="event.stopPropagation()">` +
        `${cardHtml(i)}</td></tr>`
      : "");
  }).join("") + `</table>`;
}

function cardHtml(i) {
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
    // Same rule as the table: when it happened, not when we noticed.
    const when = new Date(whenOf(i)).toLocaleString();
    return `
    <div id="i-${i.id}" class="row ${i.read ? "" : "unread"}${i.starred ? " starred" : ""}">
      <div class="meta">
        <button class="dot" title="${i.read ? "mark unread" : "mark read"}"
                onclick="patch('${i.id}',{read:${!i.read}})">${i.read ? "○" : "●"}</button>
        <span class="badge">${esc(i.skill)}</span>
        ${i.exported ? `<span class="badge exported" title="exported ${new Date(i.exported).toLocaleString()}">Anki ✓</span>` : ""}
        <span>${when}</span>
        ${i.transcript ? `<span>„${esc(i.transcript)}”</span>` : ""}
      </div>
      ${stagesDetail(i)}
      ${i.snippet ? `<details class="snippet"${OPEN.has(i.id) ? " open" : ""} ontoggle="toggleSnip('${i.id}', this.open)"><summary>source snippet (${i.snippet.length} chars)</summary><blockquote>${esc(i.snippet)}</blockquote></details>` : ""}
      ${body}
      <div class="actions">
        <button onclick="patch('${i.id}',{starred:${!i.starred}})">${i.starred ? "★" : "☆"}</button>
        <button onclick="copyResp('${i.id}')">Copy</button>
        ${cards ? (editing
          ? `<button class="primary" onclick="saveCards('${i.id}')">Save</button>
             <button onclick="cancelEdit()">Cancel</button>`
          : `<button onclick="startEdit('${i.id}')">Edit</button>`) : ""}
        <span class="spacer"></span>
        <button onclick="del('${i.id}')">Delete</button>
      </div>
    </div>`;
}

// A workflow run is the one thing here that generates something, and it
// takes 30-120s on the 32B. The click returns immediately with a run id
// and the poll below shows what became of it.
async function runWorkflow(id, name) {
  const r = await fetch("/workflows/run", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({item_id: id, workflow: name}),
  });
  if (!r.ok) {
    const body = await r.json().catch(() => ({}));
    alert("Could not run " + name + ": " + (body.detail || r.status));
    return;
  }
  await loadRuns();
  render();
}

// Returns whether anything changed, so the caller can leave the page
// alone when nothing did. Re-rendering on a timer costs the reader their
// text selection and their expanded rows — the same reason `load` diffs
// its raw body before touching the DOM.
async function loadRuns() {
  let raw;
  try { raw = await (await fetch("/workflows/runs")).text(); }
  catch (e) { return false; }
  if (raw === LAST_RUNS) return false;
  LAST_RUNS = raw;
  RUNS = JSON.parse(raw).runs || [];
  // A run that just finished wrote a stage entry, and only a reload of
  // the items will show it.
  const done = RUNS.filter(r => r.finished && !SEEN_FINISHED.has(r.id));
  if (done.length) {
    done.forEach(r => SEEN_FINISHED.add(r.id));
    load(true);
  }
  return true;
}
let LAST_RUNS = null;
const SEEN_FINISHED = new Set();

function runFor(id, name) {
  // Newest wins: a re-run should not be reported under its predecessor.
  return RUNS.filter(r => r.item_id === id && r.workflow === name).pop();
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

// ── status strip ─────────────────────────────────────────────────────
// The four questions on one line: what is running, what is queued, what
// failed, what needs me. The voice-memo pipeline is included because it
// is where work actually starts and nothing here used to show it — a
// pass can abandon at 13:13 and recover at 13:28 with no one the wiser.
//
// `passes` is launchd's run counter, which ticks on quiet passes too, so
// it is the liveness signal; `wrote` is only the last pass that had
// something to say. A stalled pipeline shows a frozen counter long
// before it shows a stale write.

let STATUS = null;

function ago(s) {
  if (s == null) return "never";
  if (s < 90) return `${Math.round(s)}s ago`;
  if (s < 5400) return `${Math.round(s / 60)}m ago`;
  if (s < 172800) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

function grp(label, body, bad) {
  return `<span class="grp${bad ? " bad" : ""}"><span class="k">${label}</span>` +
         `<span>${body}</span></span>`;
}

async function loadStatus() {
  try {
    STATUS = await (await fetch("/status")).json();
  } catch (e) {
    document.getElementById("strip").innerHTML =
      grp("status", "server unreachable", true);
    return;
  }
  const lanes = STATUS.inbox.lanes || {}, p = STATUS.pipeline || {};
  const dead = (p.dead_letter || []).length;
  const parts = [];

  const inboxBits = [`<b>${lanes.triage || 0}</b> triage`,
                     `<b>${STATUS.inbox.unread}</b> unread`];
  for (const lane of ["running", "review", "failed"])
    if (lanes[lane]) inboxBits.push(`<b>${lanes[lane]}</b> ${lane}`);
  parts.push(grp("inbox", inboxBits.join(" · ")));

  // What has been done to the library. Lane counts cannot say: an item a
  // workflow consumed stays in `library`.
  const offers = STATUS.inbox.offers || {};
  const offerNames = Object.keys(offers).sort();
  if (offerNames.length) {
    parts.push(grp("offered", offerNames
      .map(n => `<b>${offers[n]}</b> ${esc(n)}`).join(" · ")));
  }

  const stages = STATUS.inbox.stages || {};
  const names = Object.keys(stages).sort();
  if (names.length) {
    const bad = names.some(n => stages[n].rejected || stages[n].failed);
    parts.push(grp("processed", names.map(n => {
      const s = stages[n];
      const counts = ["ok", "rejected", "failed"]
        .filter(k => s[k]).map(k => `${s[k]} ${k}`).join(" · ");
      return `<b>${esc(n)}</b> ${counts}`;
    }).join(" — "), bad));
  }

  if (p.installed) {
    const bad = p.last_exit !== 0;
    parts.push(grp("memos",
      `<b>${p.runs}</b> passes · exit <b>${p.last_exit}</b> · wrote ${ago(p.last_write_age_s)}`,
      bad));
  } else {
    parts.push(grp("memos", "pipeline not installed"));
  }

  const problems = (p.recent || []).length;
  if (dead || problems) {
    const bits = [];
    if (dead) bits.push(`<b>${dead}</b> dead-letter`);
    if (problems) bits.push(`<b>${problems}</b> recent`);
    parts.push(grp("failed",
      `<span class="more" onclick="toggleDetail()">${bits.join(" · ")}</span>`, true));
  }
  document.getElementById("strip").innerHTML = parts.join("");
  if (!document.getElementById("detail").hidden) renderDetail();
}

function toggleDetail() {
  const el = document.getElementById("detail");
  el.hidden = !el.hidden;
  if (!el.hidden) renderDetail();
}

function renderDetail() {
  const p = (STATUS || {}).pipeline || {};
  const rows = [];
  for (const d of p.dead_letter || [])
    rows.push(`<div><span class="when">dead-letter</span><b>${esc(d.name)}</b> — ` +
              `${esc(d.attempts)} attempts · ${esc(d.error)}</div>`);
  for (const r of (p.recent || []).slice().reverse())
    rows.push(`<div><span class="when">${esc((r.ts || "").slice(0, 16).replace("T", " "))}</span>` +
              `${esc(r.stage || "")} ${esc(r.level || "")} <b>${esc(r.event || "")}</b> ` +
              `${esc(r.error || r.message || "")}</div>`);
  document.getElementById("detail").innerHTML =
    rows.join("") || "<div>Nothing to report.</div>";
}

async function loadCatalog() {
  try { CATALOG = (await (await fetch("/workflows/catalog")).json()).workflows || {}; }
  catch (e) { return; }
  render();
}

load();
loadStatus();
loadRuns();
loadCatalog();
setInterval(loadCatalog, 60000);   // prompts change when a skill file is edited
setInterval(load, 5000);        // results arrive while the user keeps reading
setInterval(loadStatus, 15000); // launchctl per poll — cheap, not free
setInterval(async () => {
  if (EDITING) return;          // never let a poll clobber an open editor
  const changed = await loadRuns();
  // A ticking clock is the whole point, so re-render while anything is in
  // flight even though the payload is byte-identical.
  if (changed || RUNS.some(r => !r.finished)) render();
}, 3000);
</script>
</body>
</html>
"""
