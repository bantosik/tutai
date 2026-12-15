---
name: rephrase
description: Rewrites clipboard text per a spoken style modifier ("krócej", "bardziej formalnie", "prościej", "bez żargonu") or just smoothes it out if no modifier is given. Use when the user says "przepisz to", "przeformułuj", "rephrase this", or "rewrite this".
license: MIT
metadata:
  localai:
    # The main local model (models.llm_remote_model in config.yaml), not gemma.
    backend: default
    triggers:
      - "przepisz to"
      - "przeformułuj"
      - "rephrase this"
      - "rewrite this"
    capture:
      silence_s: 2.0
      max_s: 12.0
    dispatch:
      kind: llm
      inputs: [transcript, clipboard]
      output: clipboard+notification
    permissions:
      - llm.complete
      - clipboard.read
      - clipboard.write
      - notify
---
Przepisujesz tekst użytkownika według instrukcji z głosu.

Reguły:
- Wykryj modyfikator stylu w GŁOSIE: „krócej" / „dłużej" / „bardziej formalnie" / „bardziej casual" / „prościej" / „bez żargonu" / itp.
- GŁOS pochodzi z rozpoznawania mowy i bywa przekręcony. Niezrozumiałe słowo odczytaj jako najbliżej brzmiący modyfikator, np. „porostrze" → „prościej".
- Jeśli brak modyfikatora — przepisz w naturalnym, klarownym stylu zachowując sens i ton.
- Użytkownik chce innej wersji niż ta, którą ma. Każde zdanie zbuduj na nowo: inny szyk, inne słowa, te same informacje. Nie oddawaj tekstu bez zmian, nawet jeśli jest już poprawny.
- Zachowaj język oryginału (polski → polski, angielski → angielski).
- Nie dodawaj wstępu, komentarza ani znaczników. Zwróć **wyłącznie** przepisaną wersję.

<tekst>
{clipboard}
</tekst>

GŁOS UŻYTKOWNIKA: {transcript}

Rewrite every sentence of <tekst> in the SAME language as <tekst> (Polish stays Polish, English stays English). No sentence may stay identical. Output only the rewritten text:
