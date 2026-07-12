"""HTML for the /registers web console (served by server.py).

A live instrument panel for the prompt-register machine: register file +
named library on the left, a console on the right that accepts both the
assembler mnemonics (`MOV r2, %clip`) and the voice grammar ("zastosuj
tłumacz do rejestru 1"). Executes against the real RegisterFile shared
with the menu app, and APL/ABS go through the server's actual LLM.

On top of the typed console there's an opcode builder: a bar of opcode
buttons above the input line. Clicking one opens a slot strip; register
rows, library chips, and %clip/%last chips become pick targets that fill
the slots. The builder composes a plain console command (shown live) and
runs it through the same run() path — so the UI teaches the syntax
instead of hiding it, and everything lands in the console log/history.

Kept in its own module so server.py doesn't grow another long string
constant next to the annotator's.
"""

REGISTERS_HTML = """<!DOCTYPE html>
<html lang="pl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>LocalAI — prompt registers</title>
<style>
  :root {
    color-scheme: light dark;
    --bg: #F2F3F6; --panel: #FFFFFF; --panel-2: #E9EBF0;
    --ink: #242938; --ink-dim: #6B7284; --ink-faint: #9AA1B2;
    --line: #D8DCE5; --accent: #B87A22; --accent-soft: #B87A2222;
    --ok: #3E8F58; --err: #C05248; --console-bg: #FBFBFD; --sel: #B87A2230;
    --mono: ui-monospace, "SF Mono", Menlo, Consolas, monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #14171F; --panel: #1C212C; --panel-2: #232937;
      --ink: #DCE2EE; --ink-dim: #8B93A6; --ink-faint: #5C6375;
      --line: #2C3342; --accent: #E09A3A; --accent-soft: #E09A3A22;
      --ok: #59B377; --err: #D96A5E; --console-bg: #10131A; --sel: #E09A3A38;
    }
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: var(--bg); color: var(--ink);
    font-family: var(--sans); font-size: 14px; line-height: 1.5;
  }
  ::selection { background: var(--sel); }
  .wrap {
    max-width: 1180px; margin: 0 auto; padding: 20px 20px 28px;
    display: flex; flex-direction: column; gap: 16px; min-height: 100vh;
  }
  header { display: flex; align-items: baseline; gap: 14px; flex-wrap: wrap; }
  header h1 { margin: 0; font-family: var(--mono); font-size: 19px; font-weight: 600; letter-spacing: 0.04em; }
  header h1 .amp { color: var(--accent); }
  header .sub { color: var(--ink-dim); font-size: 12.5px; }
  header a { color: var(--ink-dim); }

  .grid { display: grid; grid-template-columns: minmax(330px, 2fr) 3fr; gap: 16px; flex: 1; align-items: start; }
  @media (max-width: 860px) { .grid { grid-template-columns: 1fr; } }

  .panel { background: var(--panel); border: 1px solid var(--line); border-radius: 8px; overflow: hidden; }
  .panel + .panel { margin-top: 14px; }
  .panel-head {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 8px 12px; border-bottom: 1px solid var(--line);
  }
  .panel-head h2 {
    margin: 0; font-size: 11px; font-weight: 600; letter-spacing: 0.11em;
    text-transform: uppercase; color: var(--ink-dim);
  }
  .panel-head .hint { font-size: 11px; color: var(--ink-faint); }

  .reg-row {
    display: grid; grid-template-columns: 34px 18px 52px 1fr; gap: 8px; align-items: center;
    padding: 7px 12px; font-family: var(--mono); font-size: 12.5px;
    border: none; border-bottom: 1px solid var(--line);
    cursor: pointer; background: none; width: 100%; text-align: left; color: inherit;
  }
  .reg-row:last-of-type { border-bottom: none; }
  .reg-row:hover { background: var(--panel-2); }
  .reg-row:focus-visible, .cin:focus-visible, button:focus-visible,
  input:focus-visible, textarea:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .reg-name { color: var(--accent); font-weight: 600; }
  .reg-kind { color: var(--ink-faint); font-weight: 600; text-align: center; }
  .reg-kind.code { color: var(--accent); }
  .reg-len { color: var(--ink-faint); font-size: 11px; text-align: right; font-variant-numeric: tabular-nums; }
  .reg-preview { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .reg-row.empty .reg-preview, .reg-row.empty .reg-name { color: var(--ink-faint); }
  .reg-detail { border-bottom: 1px solid var(--line); background: var(--panel-2); padding: 10px 12px; }
  .reg-detail pre {
    margin: 0 0 8px; font-family: var(--mono); font-size: 12px; white-space: pre-wrap;
    word-break: break-word; max-height: 180px; overflow: auto;
  }
  .row-actions { display: flex; gap: 8px; }
  button.small {
    font-size: 11.5px; padding: 3px 10px; border-radius: 5px;
    border: 1px solid var(--line); background: var(--panel); color: var(--ink); cursor: pointer;
  }
  button.small:hover { border-color: var(--accent); color: var(--accent); }

  .lib { padding: 10px 12px; display: flex; flex-wrap: wrap; gap: 6px; }
  .lib .none { color: var(--ink-faint); font-size: 12px; }
  .chip {
    font-family: var(--mono); font-size: 11.5px; padding: 3px 9px; border-radius: 99px;
    border: 1px solid var(--line); background: var(--panel-2); color: var(--ink); cursor: pointer;
  }
  .chip:hover { border-color: var(--accent); }
  .chip .at { color: var(--accent); }
  .chip.skill { border-style: dashed; background: transparent; color: var(--ink-dim); }
  .chip.skill .at { color: var(--ink-faint); }

  .pseudo-body { padding: 10px 12px; display: flex; flex-direction: column; gap: 6px; }
  .pseudo-row { display: flex; align-items: baseline; gap: 8px; }
  .pseudo-row .prev {
    font-family: var(--mono); font-size: 11.5px; color: var(--ink-dim);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0;
  }
  .pseudo-row .prev.empty { color: var(--ink-faint); }

  /* pick mode: valid targets get a dashed accent outline */
  .pickable { outline: 1.5px dashed var(--accent); outline-offset: -1.5px; }
  .unpickable { opacity: 0.45; pointer-events: none; }

  .console {
    display: flex; flex-direction: column; background: var(--console-bg);
    border: 1px solid var(--line); border-radius: 8px;
    min-height: 420px; height: calc(100vh - 140px); max-height: 820px; overflow: hidden;
  }
  @media (max-width: 860px) { .console { height: 64vh; min-height: 380px; } }
  .console .panel-head { background: var(--panel); }
  #log { flex: 1; overflow-y: auto; padding: 12px 14px; font-family: var(--mono); font-size: 12.5px; line-height: 1.55; }
  #log .entry { margin-bottom: 2px; white-space: pre-wrap; word-break: break-word; }
  #log .cmd::before { content: "\\25B8 "; color: var(--accent); font-weight: 700; }
  #log .ok { color: var(--ok); }
  #log .err { color: var(--err); }
  #log .info { color: var(--ink-dim); }
  #log .dim { color: var(--ink-faint); }
  #log .trace { color: var(--ink-faint); font-size: 11.5px; }
  #log .promptdump {
    border-left: 2px solid var(--accent); margin: 4px 0 6px; padding: 4px 10px;
    color: var(--ink-dim); white-space: pre-wrap; word-break: break-word; font-size: 12px;
  }
  #log .gap { height: 8px; }
  #log table.help { border-collapse: collapse; margin: 4px 0 6px; }
  #log table.help td { padding: 1px 14px 1px 0; vertical-align: top; color: var(--ink-dim); font-size: 12px; }
  #log table.help td:first-child { color: var(--accent); white-space: nowrap; }

  /* opcode builder */
  #builder {
    display: none; flex-wrap: wrap; align-items: center; gap: 8px;
    padding: 9px 14px; border-top: 1px solid var(--line);
    background: var(--accent-soft); font-family: var(--mono); font-size: 12.5px;
  }
  #builder.open { display: flex; }
  #builder .bop { color: var(--accent); font-weight: 700; }
  #builder .opnd {
    padding: 2px 8px; border-radius: 5px; border: 1px solid var(--line);
    background: var(--panel); cursor: pointer; font-family: var(--mono); font-size: 12px;
    color: var(--ink);
  }
  #builder .opnd:hover { border-color: var(--err); color: var(--err); }
  #builder .slot-hint { color: var(--ink-dim); font-size: 12px; font-family: var(--sans); font-style: italic; }
  #builder .composed { color: var(--ink-faint); font-size: 11.5px; margin-left: auto; }
  #builder label.inplace { display: flex; align-items: center; gap: 4px; font-size: 12px; color: var(--ink-dim); font-family: var(--sans); }
  #builder input.bname {
    font-family: var(--mono); font-size: 12px; padding: 3px 8px; width: 150px;
    border: 1px solid var(--line); border-radius: 5px; background: var(--panel); color: var(--ink);
  }
  #builder textarea.btext {
    width: 100%; min-height: 60px; resize: vertical; font-family: var(--mono); font-size: 12px;
    border: 1px solid var(--line); border-radius: 5px; background: var(--panel); color: var(--ink); padding: 6px 8px;
  }
  #builder button.run {
    border-color: var(--accent); color: var(--accent); font-weight: 600;
  }
  #builder button.run:disabled { opacity: 0.4; cursor: not-allowed; }

  .opbar {
    display: flex; flex-wrap: wrap; gap: 5px; padding: 8px 14px;
    border-top: 1px solid var(--line); background: var(--panel);
  }
  .opbtn {
    font-family: var(--mono); font-size: 11.5px; font-weight: 600; letter-spacing: 0.03em;
    padding: 3px 9px; border-radius: 5px; border: 1px solid var(--line);
    background: transparent; color: var(--ink-dim); cursor: pointer;
  }
  .opbtn:hover { border-color: var(--accent); color: var(--accent); }
  .opbtn.active { border-color: var(--accent); color: var(--accent); background: var(--accent-soft); }
  .opbtn.llm::after { content: " ✦"; color: var(--accent); font-weight: 400; }

  .inputline { display: flex; align-items: center; gap: 8px; padding: 9px 14px; border-top: 1px solid var(--line); background: var(--panel); }
  .inputline .caret { color: var(--accent); font-family: var(--mono); font-weight: 700; }
  .cin { flex: 1; font-family: var(--mono); font-size: 13px; background: transparent; border: none; color: var(--ink); padding: 2px 0; }
  .cin:focus { outline: none; }
  .cin::placeholder { color: var(--ink-faint); }
  .cin:disabled { opacity: 0.5; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>PROMPT<span class="amp">/</span>REGISTERS</h1>
    <span class="sub">konsola na żywo — wspólny stan z appką głosową · APL/ABS przez lokalny LLM · <a href="/annotate">annotator</a></span>
  </header>

  <div class="grid">
    <section>
      <div class="panel">
        <div class="panel-head">
          <h2>Register file</h2>
          <span class="hint">&fnof; = wygląda na kod · klik = podgląd / operand</span>
        </div>
        <div id="regfile"></div>
      </div>

      <div class="panel">
        <div class="panel-head"><h2>@ Library</h2><span class="hint">pełne = zapisane (STO) · przerywane = skill</span></div>
        <div class="lib" id="library"></div>
      </div>

      <div class="panel">
        <div class="panel-head"><h2>Dane zewnętrzne</h2><span class="hint">schowek macOS · ostatni wynik</span></div>
        <div class="pseudo-body" id="pseudo"></div>
      </div>
    </section>

    <section class="console">
      <div class="panel-head">
        <h2>Console</h2>
        <span class="hint">&uarr;/&darr; historia · <code>help</code> = ściąga · Esc = anuluj budowanie</span>
      </div>
      <div id="log" role="log" aria-live="polite"></div>
      <div id="builder"></div>
      <div class="opbar" id="opbar"></div>
      <div class="inputline">
        <span class="caret" aria-hidden="true">&#9656;</span>
        <input class="cin" id="cin" type="text" autocomplete="off" spellcheck="false"
               placeholder="kliknij opcode powyżej albo pisz: MOV r1, %clip · zastosuj translate do rejestru 1"
               aria-label="Opcode or voice command" />
      </div>
    </section>
  </div>
</div>

<script>
(function () {
  "use strict";
  var logEl = document.getElementById("log");
  var cin = document.getElementById("cin");
  var builderEl = document.getElementById("builder");
  var history = [], histPos = 0;
  var lastState = { ring: [], named: {}, skills: {}, clip_preview: "", last_preview: "" };
  var openDetail = -1;

  function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }
  function previewText(text, limit) {
    var flat = String(text).split(/\\s+/).join(" ").trim();
    return flat.length <= limit ? flat : flat.slice(0, limit - 1) + "\\u2026";
  }
  function looksLikeCode(text) { return /\\{(?:[1-9]|transcript|clipboard|input)\\}/.test(text); }
  function normName(raw) {
    return raw.trim().toLowerCase().replace(/[\\s_]+/g, "-").replace(/^-+|-+$/g, "");
  }

  function append(cls, html) {
    var div = document.createElement("div");
    div.className = "entry " + cls;
    div.innerHTML = html;
    logEl.appendChild(div);
    logEl.scrollTop = logEl.scrollHeight;
    return div;
  }
  function gap() { var d = document.createElement("div"); d.className = "gap"; logEl.appendChild(d); }
  function dumpPre(text) {
    var div = document.createElement("div");
    div.className = "promptdump";
    div.textContent = text;
    logEl.appendChild(div);
    logEl.scrollTop = logEl.scrollHeight;
  }

  // ── opcode builder ───────────────────────────────────────────────────
  // Each op declares its operand slots; picking targets (register rows,
  // library chips, %clip/%last) fills them. The builder composes a plain
  // console command and pushes it through run() — same path as typing.
  var OPS = {
    MOV: { desc: "kopiuj: najpierw cel, potem źródło", llm: false, slots: [
      { label: "cel — kliknij rejestr (może być pusty)", accepts: ["reg"], allowEmpty: true },
      { label: "źródło — rejestr / @nazwa / %clip / %last", accepts: ["reg", "lib", "pseudo"] }
    ], auto: true },
    SET: { desc: "wpisz/wklej tekst prosto do rejestru", llm: false, slots: [
      { label: "cel — kliknij rejestr", accepts: ["reg"], allowEmpty: true }
    ], needsText: true },
    APL: { desc: "wykonaj kod na danych (LLM) → wolny rejestr", llm: true, slots: [
      { label: "kod — rejestr albo @nazwa z biblioteki", accepts: ["reg", "lib"] },
      { label: "dane — rejestr / %clip / %last (można kilka)", accepts: ["reg", "pseudo"], variadic: true }
    ], min: 2, inplace: true },
    FEW: { desc: "pary (wejście, wyjście) → prompt few-shot, bez LLM", llm: false, slots: [
      { label: null, accepts: ["reg"], variadic: true, pair: true }
    ], min: 2, even: true },
    ABS: { desc: "pary (wejście, wyjście) → LLM wyprowadza instrukcję", llm: true, slots: [
      { label: null, accepts: ["reg"], variadic: true, pair: true }
    ], min: 2, even: true },
    CAT: { desc: "sklej rejestry (pusta linia między) → wolny rejestr", llm: false, slots: [
      { label: "rejestry po kolei (min. 2)", accepts: ["reg"], variadic: true }
    ], min: 2 },
    SWP: { desc: "zamień zawartość dwóch rejestrów", llm: false, slots: [
      { label: "pierwszy rejestr", accepts: ["reg"] },
      { label: "drugi rejestr", accepts: ["reg"] }
    ], auto: true },
    STO: { desc: "zapisz rejestr do biblioteki @ pod nazwą", llm: false, slots: [
      { label: "źródło — kliknij rejestr", accepts: ["reg"] }
    ], needsName: true },
    OUT: { desc: "skopiuj do schowka macOS", llm: false, slots: [
      { label: "źródło — rejestr albo @nazwa", accepts: ["reg", "lib"] }
    ], auto: true },
    CLR: { desc: "wyczyść rejestr (Uruchom bez wyboru = wszystkie)", llm: false, slots: [
      { label: "rejestr — albo od razu Uruchom (wyczyści wszystkie)", accepts: ["reg"], allowEmpty: true }
    ], auto: true, allowRunEmpty: true },
    SHOW: { desc: "wypisz niepuste rejestry w konsoli", llm: false, slots: [], immediate: true }
  };
  var OP_ORDER = ["MOV", "SET", "APL", "FEW", "ABS", "CAT", "SWP", "STO", "OUT", "CLR", "SHOW"];
  var builder = null; // {op, operands: [], name: "", text: "", inplace: false}

  function currentSlot() {
    if (!builder) return null;
    var def = OPS[builder.op], n = builder.operands.length;
    if (n < def.slots.length) return def.slots[n];
    var last = def.slots[def.slots.length - 1];
    return last && last.variadic ? last : null;
  }
  function slotAccepts(kind) {
    var s = currentSlot();
    return !!(s && s.accepts.indexOf(kind) !== -1);
  }
  function slotAllowsEmptyReg() {
    var s = currentSlot();
    return !!(s && s.allowEmpty);
  }
  function canRun() {
    if (!builder) return false;
    var def = OPS[builder.op], n = builder.operands.length;
    if (def.needsName) return n >= 1 && normName(builder.name).length > 0;
    if (def.needsText) return n >= 1 && builder.text.trim().length > 0;
    if (def.even) return n >= (def.min || 2) && n % 2 === 0;
    if (def.min) return n >= def.min;
    if (def.allowRunEmpty) return true;
    return n >= def.slots.length;
  }
  function composed() {
    var def = OPS[builder.op];
    if (builder.op === "STO") {
      return "STO @" + (normName(builder.name) || "\\u2026") + ", " + (builder.operands[0] || "\\u2026");
    }
    if (builder.op === "SET") {
      return "SET " + (builder.operands[0] || "\\u2026") + " " + (builder.text || "\\u2026");
    }
    if (builder.op === "CLR") {
      return builder.operands.length ? "CLR " + builder.operands[0] : "CLR *";
    }
    var head = builder.op + (builder.inplace ? "!" : "");
    return head + " " + (builder.operands.length ? builder.operands.join(", ") : "\\u2026");
  }
  function startOp(op) {
    var def = OPS[op];
    if (def.immediate) { cancelBuilder(); run(op); return; }
    builder = { op: op, operands: [], name: "", text: "", inplace: false };
    renderBuilder();
    render();
  }
  function cancelBuilder() {
    builder = null;
    renderBuilder();
    render();
  }
  function pick(ref, kind) {
    if (!builder || !slotAccepts(kind)) return false;
    builder.operands.push(ref);
    var def = OPS[builder.op];
    if (def.auto && !def.needsText && !def.needsName && currentSlot() === null) {
      doRun();
      return true;
    }
    renderBuilder();
    render();
    return true;
  }
  function doRun() {
    var cmd = composed();
    cancelBuilder();
    run(cmd);
  }
  function renderBuilder() {
    builderEl.innerHTML = "";
    document.querySelectorAll(".opbtn").forEach(function (b) {
      b.classList.toggle("active", !!builder && b.dataset.op === builder.op);
    });
    if (!builder) { builderEl.classList.remove("open"); return; }
    builderEl.classList.add("open");
    var def = OPS[builder.op];

    var bop = document.createElement("span");
    bop.className = "bop";
    bop.textContent = builder.op + (builder.inplace ? "!" : "");
    builderEl.appendChild(bop);

    builder.operands.forEach(function (ref, i) {
      var chip = document.createElement("button");
      chip.type = "button";
      chip.className = "opnd";
      chip.title = "usuń ten i kolejne operandy";
      chip.textContent = ref + " \\u00D7";
      chip.addEventListener("click", function () {
        builder.operands = builder.operands.slice(0, i);
        renderBuilder(); render();
      });
      builderEl.appendChild(chip);
    });

    var slot = currentSlot();
    if (slot) {
      var hint = document.createElement("span");
      hint.className = "slot-hint";
      if (slot.pair) {
        var n = builder.operands.length;
        hint.textContent = "kliknij " + (n % 2 === 0 ? "WEJŚCIE" : "WYJŚCIE") +
          " pary " + (Math.floor(n / 2) + 1) + " (rejestr)";
      } else {
        hint.textContent = slot.label;
      }
      builderEl.appendChild(hint);
    }

    if (def.inplace) {
      var lab = document.createElement("label");
      lab.className = "inplace";
      var cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = builder.inplace;
      cb.addEventListener("change", function () { builder.inplace = cb.checked; renderBuilder(); });
      lab.appendChild(cb);
      lab.appendChild(document.createTextNode("w miejscu"));
      builderEl.appendChild(lab);
    }
    if (def.needsName) {
      var ni = document.createElement("input");
      ni.className = "bname";
      ni.placeholder = "@nazwa\\u2026";
      ni.value = builder.name;
      ni.addEventListener("input", function () { builder.name = ni.value; refreshRunState(); });
      ni.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" && canRun()) doRun();
      });
      builderEl.appendChild(ni);
    }

    var runBtn = document.createElement("button");
    runBtn.type = "button";
    runBtn.className = "small run";
    runBtn.id = "brun";
    runBtn.textContent = "Uruchom";
    runBtn.disabled = !canRun();
    runBtn.addEventListener("click", function () { if (canRun()) doRun(); });

    var cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "small";
    cancelBtn.textContent = "Anuluj";
    cancelBtn.addEventListener("click", cancelBuilder);

    var comp = document.createElement("span");
    comp.className = "composed";
    comp.id = "bcomposed";
    comp.textContent = composed();

    builderEl.appendChild(runBtn);
    builderEl.appendChild(cancelBtn);
    builderEl.appendChild(comp);

    if (def.needsText) {
      var ta = document.createElement("textarea");
      ta.className = "btext";
      ta.placeholder = "tekst do rejestru \\u2014 wklej cokolwiek (mo\\u017Ce by\\u0107 wieloliniowy)\\u2026";
      ta.value = builder.text;
      ta.addEventListener("input", function () { builder.text = ta.value; refreshRunState(); });
      builderEl.appendChild(ta);
      if (builder.operands.length) ta.focus();
    }
    if (def.needsName && builder.operands.length) {
      var nameInput = builderEl.querySelector(".bname");
      if (nameInput) nameInput.focus();
    }
  }
  function refreshRunState() {
    var btn = document.getElementById("brun");
    if (btn) btn.disabled = !canRun();
    var comp = document.getElementById("bcomposed");
    if (comp) comp.textContent = composed();
  }

  var opbar = document.getElementById("opbar");
  OP_ORDER.forEach(function (op) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "opbtn" + (OPS[op].llm ? " llm" : "");
    b.dataset.op = op;
    b.textContent = op;
    b.title = OPS[op].desc + (OPS[op].llm ? " (\\u2726 wo\\u0142a LLM)" : "");
    b.addEventListener("click", function () {
      if (builder && builder.op === op) cancelBuilder();
      else startOp(op);
    });
    opbar.appendChild(b);
  });

  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && builder) { cancelBuilder(); ev.preventDefault(); }
  });

  // ── state polling ────────────────────────────────────────────────────
  async function refresh() {
    try {
      var r = await fetch("/registers/state");
      lastState = await r.json();
      render();
    } catch (e) { /* server briefly away — next poll retries */ }
  }

  function render() {
    var rf = document.getElementById("regfile");
    rf.innerHTML = "";
    var pickReg = !!builder && slotAccepts("reg");
    var pickEmptyOk = slotAllowsEmptyReg();
    lastState.ring.forEach(function (v, i) {
      var empty = !v.trim();
      var row = document.createElement("button");
      row.type = "button";
      var pickableRow = pickReg && (!empty || pickEmptyOk);
      row.className = "reg-row" + (empty ? " empty" : "") +
        (pickableRow ? " pickable" : "") +
        (pickReg && !pickableRow ? " unpickable" : "");
      row.innerHTML =
        '<span class="reg-name">r' + i + "</span>" +
        '<span class="reg-kind' + (looksLikeCode(v) ? " code" : "") + '">' +
          (empty ? "" : (looksLikeCode(v) ? "&fnof;" : "&middot;")) + "</span>" +
        '<span class="reg-len">' + (empty ? "" : v.length + " zn.") + "</span>" +
        '<span class="reg-preview">' + (empty ? "&mdash;" : esc(previewText(v, 46))) + "</span>";
      row.addEventListener("click", function () {
        if (pick("r" + i, "reg")) return;
        if (empty) return;
        openDetail = openDetail === i ? -1 : i;
        render();
      });
      rf.appendChild(row);
      if (openDetail === i && !empty && !builder) {
        var det = document.createElement("div");
        det.className = "reg-detail";
        var pre = document.createElement("pre");
        pre.textContent = v;
        det.appendChild(pre);
        var actions = document.createElement("div");
        actions.className = "row-actions";
        [["Kopiuj (OUT r" + i + ")", "OUT r" + i], ["Wyczyść", "CLR r" + i]].forEach(function (spec) {
          var b = document.createElement("button");
          b.className = "small";
          b.textContent = spec[0];
          b.addEventListener("click", function (ev) {
            ev.stopPropagation();
            if (spec[1].indexOf("CLR") === 0) openDetail = -1;
            run(spec[1]);
          });
          actions.appendChild(b);
        });
        det.appendChild(actions);
        rf.appendChild(det);
      }
    });

    var lib = document.getElementById("library");
    lib.innerHTML = "";
    var named = lastState.named || {};
    var skills = lastState.skills || {};
    var pickLib = !!builder && slotAccepts("lib");
    function addChip(name, body, extraClass, label) {
      var chip = document.createElement("button");
      chip.type = "button";
      chip.className = "chip" + (extraClass ? " " + extraClass : "") + (pickLib ? " pickable" : "");
      chip.innerHTML = '<span class="at">@</span>' + esc(name);
      chip.title = body;
      chip.addEventListener("click", function () {
        if (pick("@" + name, "lib")) return;
        append("info", label + ":");
        dumpPre(body);
        gap();
      });
      lib.appendChild(chip);
    }
    Object.keys(named).sort().forEach(function (n) {
      addChip(n, named[n], "", "@" + esc(n) + " (zapisany)");
    });
    Object.keys(skills).sort().forEach(function (n) {
      if (Object.prototype.hasOwnProperty.call(named, n)) return;
      addChip(n, skills[n], "skill", "@" + esc(n) + " (skill \\u2014 SKILL.md)");
    });
    if (!lib.childNodes.length) {
      lib.innerHTML = '<span class="none">pusto \\u2014 STO / \\u201Ezapisz rejestr N jako nazwa\\u201D</span>';
    }

    var pseudo = document.getElementById("pseudo");
    pseudo.innerHTML = "";
    var pickPseudo = !!builder && slotAccepts("pseudo");
    [
      ["%clip", lastState.clip_preview, "(pusty schowek)"],
      ["%last", lastState.last_preview, "(brak wyniku)"]
    ].forEach(function (spec) {
      var rowEl = document.createElement("div");
      rowEl.className = "pseudo-row";
      var chip = document.createElement("button");
      chip.type = "button";
      chip.className = "chip" + (pickPseudo ? " pickable" : "");
      chip.textContent = spec[0];
      chip.addEventListener("click", function () { pick(spec[0], "pseudo"); });
      var prev = document.createElement("span");
      prev.className = "prev" + (spec[1] ? "" : " empty");
      prev.textContent = spec[1] || spec[2];
      rowEl.appendChild(chip);
      rowEl.appendChild(prev);
      pseudo.appendChild(rowEl);
    });
  }

  // ── console ──────────────────────────────────────────────────────────
  var HELP_ROWS = [
    ["MOV r2, %clip", "\\u201Erejestr 2 ze schowka\\u201D \\u00B7 \\u201Ecopy clipboard to register 2\\u201D"],
    ["MOV r3, r1", "\\u201Eskopiuj rejestr 1 do rejestru 3\\u201D"],
    ["MOV r3, @nazwa", "\\u201Ewczytaj nazwa do rejestru 3\\u201D (nazwa = library lub skill)"],
    ["MOV r4, %last", "\\u201Ezapisz wynik do rejestru 4\\u201D"],
    ["APL @kod, r1[, r2]", "\\u201Ezastosuj kod do rejestru 1 [i 2]\\u201D \\u2014 wynik \\u2192 wolny rejestr"],
    ["APL! r3, r1", "\\u201Ezastosuj rejestr 3 do rejestru 1 w miejscu\\u201D"],
    ["APL @kod, %clip", "\\u201Ezastosuj kod do schowka\\u201D"],
    ["FEW we1, wy1[, we2, wy2\\u2026]", "\\u201Ezbuduj few shot z rejestr\\u00F3w 1 2 [3 4]\\u201D \\u2014 pary \\u2192 prompt few-shot z {1}, bez LLM"],
    ["ABS we1, wy1[, we2, wy2\\u2026]", "\\u201Ewyprowad\\u017A prompt z rejestr\\u00F3w 1 i 2\\u201D \\u2014 LLM indukuje instrukcj\\u0119 z par (odwrotno\\u015B\\u0107 APL)"],
    ["CAT r1, r2[, r3]", "\\u201Epo\\u0142\\u0105cz rejestry 1 i 2\\u201D \\u2192 wolny rejestr"],
    ["SWP r1, r2", "\\u201Ezamie\\u0144 rejestry 1 i 2\\u201D"],
    ["STO @nazwa, r2", "\\u201Ezapisz rejestr 2 jako nazwa\\u201D"],
    ["OUT r2 / PASTE r2", "\\u201Eskopiuj rejestr 2\\u201D / \\u201Ewklej rejestr 2\\u201D (z web = kopiuje, \\u2318V r\\u0119cznie)"],
    ["CLR r3 / CLR *", "\\u201Ewyczy\\u015B\\u0107 rejestr 3\\u201D / \\u201Ewyczy\\u015B\\u0107 rejestry\\u201D"],
    ["SHOW", "\\u201Epoka\\u017C rejestry\\u201D"],
    ["SET r2 tekst\\u2026", "(tylko konsola) bezpo\\u015Bredni zapis do rejestru"]
  ];
  function printHelp() {
    var t = document.createElement("table");
    t.className = "help";
    HELP_ROWS.forEach(function (r) {
      var tr = document.createElement("tr");
      var td1 = document.createElement("td"); td1.textContent = r[0];
      var td2 = document.createElement("td"); td2.textContent = r[1];
      tr.appendChild(td1); tr.appendChild(td2); t.appendChild(tr);
    });
    logEl.appendChild(t);
    append("dim", "Rejestry: r0\\u2013r7 \\u00B7 \\u017Ar\\u00F3d\\u0142a: @nazwa, %clip, %last \\u00B7 wynik bez celu \\u2192 najni\\u017Cszy wolny rejestr \\u00B7 przyciski z \\u2726 wo\\u0142aj\\u0105 LLM");
    logEl.scrollTop = logEl.scrollHeight;
  }

  var busy = false;
  async function run(text) {
    text = text.trim();
    if (!text || busy) return;
    append("cmd", esc(text));
    history.push(text); histPos = history.length;

    var lower = text.toLowerCase();
    if (lower === "help" || lower === "pomoc" || lower === "?") { printHelp(); gap(); return; }

    busy = true;
    cin.disabled = true;
    var pending = append("dim", "\\u2026");
    try {
      var r = await fetch("/registers/exec", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ command: text })
      });
      var data = await r.json();
      pending.remove();
      if (data.op) append("trace", "\\u21B3 " + esc(data.op) + (data.duration_ms != null ? "   (" + data.duration_ms + " ms)" : ""));
      if (data.prompt) { append("dim", "prompt \\u2192 /llm:"); dumpPre(data.prompt); }
      if (data.ok) append("ok", esc(data.status));
      else append("err", esc(data.error || "b\\u0142\\u0105d"));
    } catch (e) {
      pending.remove();
      append("err", "serwer nie odpowiada: " + esc(String(e)));
    } finally {
      busy = false;
      cin.disabled = false;
      cin.focus();
      gap();
      refresh();
    }
  }

  cin.addEventListener("keydown", function (ev) {
    if (ev.key === "Enter") {
      var v = cin.value; cin.value = "";
      if (builder) cancelBuilder();
      run(v);
    } else if (ev.key === "ArrowUp") {
      if (histPos > 0) { histPos--; cin.value = history[histPos]; ev.preventDefault(); }
    } else if (ev.key === "ArrowDown") {
      if (histPos < history.length - 1) { histPos++; cin.value = history[histPos]; }
      else { histPos = history.length; cin.value = ""; }
      ev.preventDefault();
    }
  });

  append("info", "PROMPT/REGISTERS \\u2014 stan wsp\\u00F3lny z appk\\u0105 g\\u0142osow\\u0105 (registers.json). Kliknij opcode pod konsol\\u0105 i sk\\u0142adaj operandy klikaj\\u0105c rejestry / chipy \\u2014 albo po prostu pisz.");
  append("info", "Spr\\u00F3buj: <b>MOV</b> \\u2192 kliknij pusty rejestr \\u2192 kliknij %clip. Albo <b>APL</b> \\u2192 @translate \\u2192 r1 \\u2192 Uruchom. <b>help</b> = pe\\u0142na \\u015Bci\\u0105ga.");
  gap();
  refresh();
  setInterval(refresh, 2500);
  cin.focus();
})();
</script>
</body>
</html>
"""
