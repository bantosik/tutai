"""HTML for the /registers web console (served by server.py).

A live instrument panel for the prompt-register machine: register file +
named library on the left, a console on the right that accepts both the
assembler mnemonics (`MOV r2, %clip`) and the voice grammar ("zastosuj
tłumacz do rejestru 1"). Executes against the real RegisterFile shared
with the menu app, and APL goes through the server's actual LLM.

Kept in its own module so server.py doesn't grow another 400-line string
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
  .reg-row:focus-visible, .cin:focus-visible, button:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .reg-name { color: var(--accent); font-weight: 600; }
  .reg-kind { color: var(--ink-faint); font-weight: 600; text-align: center; }
  .reg-kind.code { color: var(--accent); }
  .reg-len { color: var(--ink-faint); font-size: 11px; text-align: right; font-variant-numeric: tabular-nums; }
  .reg-preview { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .reg-row.empty .reg-preview, .reg-row.empty .reg-name { color: var(--ink-faint); }
  .reg-row.empty { cursor: default; }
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

  .clip-body { padding: 10px 12px; font-family: var(--mono); font-size: 12px; color: var(--ink-dim); }
  .clip-body .empty { color: var(--ink-faint); }

  .console {
    display: flex; flex-direction: column; background: var(--console-bg);
    border: 1px solid var(--line); border-radius: 8px;
    min-height: 420px; height: calc(100vh - 140px); max-height: 780px; overflow: hidden;
  }
  @media (max-width: 860px) { .console { height: 60vh; min-height: 340px; } }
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
    <span class="sub">konsola na żywo — wspólny stan z appką głosową · APL przez lokalny LLM · <a href="/annotate">annotator</a></span>
  </header>

  <div class="grid">
    <section>
      <div class="panel">
        <div class="panel-head">
          <h2>Register file</h2>
          <span class="hint">&fnof; = wygląda na kod · klik = podgląd</span>
        </div>
        <div id="regfile"></div>
      </div>

      <div class="panel">
        <div class="panel-head"><h2>@ Library</h2><span class="hint">pełne = zapisane (STO) · przerywane = skill</span></div>
        <div class="lib" id="library"></div>
      </div>

      <div class="panel">
        <div class="panel-head"><h2>%clip / %last</h2><span class="hint">prawdziwy schowek macOS</span></div>
        <div class="clip-body" id="pseudo"></div>
      </div>
    </section>

    <section class="console">
      <div class="panel-head">
        <h2>Console</h2>
        <span class="hint">&uarr;/&darr; historia · <code>help</code> = ściąga</span>
      </div>
      <div id="log" role="log" aria-live="polite"></div>
      <div class="inputline">
        <span class="caret" aria-hidden="true">&#9656;</span>
        <input class="cin" id="cin" type="text" autocomplete="off" spellcheck="false"
               placeholder="MOV r1, %clip   ·   zastosuj streszczenie do rejestru 1"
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
  var history = [], histPos = 0;
  var lastState = { ring: [], named: {}, skills: {}, clip_preview: "", last_preview: "" };
  var openDetail = -1;

  function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }
  function previewText(text, limit) {
    var flat = String(text).split(/\\s+/).join(" ").trim();
    return flat.length <= limit ? flat : flat.slice(0, limit - 1) + "\\u2026";
  }
  function looksLikeCode(text) { return /\\{(?:[1-9]|transcript|clipboard|input)\\}/.test(text); }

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
    lastState.ring.forEach(function (v, i) {
      var empty = !v.trim();
      var row = document.createElement("button");
      row.type = "button";
      row.className = "reg-row" + (empty ? " empty" : "");
      row.innerHTML =
        '<span class="reg-name">r' + i + "</span>" +
        '<span class="reg-kind' + (looksLikeCode(v) ? " code" : "") + '">' +
          (empty ? "" : (looksLikeCode(v) ? "&fnof;" : "&middot;")) + "</span>" +
        '<span class="reg-len">' + (empty ? "" : v.length + " zn.") + "</span>" +
        '<span class="reg-preview">' + (empty ? "&mdash;" : esc(previewText(v, 46))) + "</span>";
      if (!empty) {
        row.addEventListener("click", function () { openDetail = openDetail === i ? -1 : i; render(); });
      }
      rf.appendChild(row);
      if (openDetail === i && !empty) {
        var det = document.createElement("div");
        det.className = "reg-detail";
        var pre = document.createElement("pre");
        pre.textContent = v;
        det.appendChild(pre);
        var actions = document.createElement("div");
        actions.className = "row-actions";
        [["Kopiuj (OUT r" + i + ")", "OUT r" + i], ["Wyczy\\u015B\\u0107", "CLR r" + i]].forEach(function (spec) {
          var b = document.createElement("button");
          b.className = "small";
          b.textContent = spec[0];
          b.addEventListener("click", function (ev) { ev.stopPropagation(); if (spec[1].indexOf("CLR") === 0) openDetail = -1; run(spec[1]); });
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
    function addChip(name, body, extraClass, label) {
      var chip = document.createElement("button");
      chip.type = "button";
      chip.className = "chip" + (extraClass ? " " + extraClass : "");
      chip.innerHTML = '<span class="at">@</span>' + esc(name);
      chip.title = body;
      chip.addEventListener("click", function () {
        append("info", label + ":");
        dumpPre(body);
        gap();
      });
      lib.appendChild(chip);
    }
    Object.keys(named).sort().forEach(function (n) {
      addChip(n, named[n], "", "@" + esc(n) + " (zapisany)");
    });
    // kind:llm skills — callable through the same @name fallback. A saved
    // named register shadows the skill of the same name, so skip those.
    Object.keys(skills).sort().forEach(function (n) {
      if (Object.prototype.hasOwnProperty.call(named, n)) return;
      addChip(n, skills[n], "skill", "@" + esc(n) + " (skill \\u2014 SKILL.md)");
    });
    if (!lib.childNodes.length) {
      lib.innerHTML = '<span class="none">pusto \\u2014 \\u201Ezapisz rejestr N jako nazwa\\u201D / STO @nazwa, rN</span>';
    }

    var pseudo = document.getElementById("pseudo");
    pseudo.innerHTML =
      "%clip: " + (lastState.clip_preview ? esc(lastState.clip_preview) : '<span class="empty">(pusty)</span>') +
      "<br>%last: " + (lastState.last_preview ? esc(lastState.last_preview) : '<span class="empty">(brak)</span>');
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
    append("dim", "Rejestry: r0\\u2013r7 \\u00B7 \\u017Ar\\u00F3d\\u0142a: @nazwa, %clip, %last \\u00B7 wynik bez celu \\u2192 najni\\u017Cszy wolny rejestr");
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
    if (ev.key === "Enter") { var v = cin.value; cin.value = ""; run(v); }
    else if (ev.key === "ArrowUp") {
      if (histPos > 0) { histPos--; cin.value = history[histPos]; ev.preventDefault(); }
    } else if (ev.key === "ArrowDown") {
      if (histPos < history.length - 1) { histPos++; cin.value = history[histPos]; }
      else { histPos = history.length; cin.value = ""; }
      ev.preventDefault();
    }
  });

  append("info", "PROMPT/REGISTERS \\u2014 stan wsp\\u00F3lny z appk\\u0105 g\\u0142osow\\u0105 (registers.json), APL idzie przez lokalny LLM. Op deterministyczny = ms, APL = 5\\u201315 s.");
  append("info", "Spr\\u00F3buj: <b>MOV r1, %clip</b> \\u00B7 <b>zastosuj translate do rejestru 1</b> (skill jako kod) \\u00B7 <b>help</b>.");
  gap();
  refresh();
  setInterval(refresh, 2500);
  cin.focus();
})();
</script>
</body>
</html>
"""
