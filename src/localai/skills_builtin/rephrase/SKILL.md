---
name: rephrase
description: Rewrites clipboard text per a spoken style modifier ("krócej", "bardziej formalnie", "prościej", "bez żargonu") or just smoothes it out if no modifier is given. Use when the user says "przepisz to", "przeformułuj", "rephrase this", or "rewrite this".
license: MIT
metadata:
  localai:
    backend: gemma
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
Przepisujesz tekst ze schowka według instrukcji z głosu.

GŁOS UŻYTKOWNIKA: {transcript}

TEKST DO PRZEPISANIA:
{clipboard}

Reguły:
- Wykryj modyfikator stylu w GŁOSIE: „krócej" / „dłużej" / „bardziej formalnie" / „bardziej casual" / „prościej" / „bez żargonu" / itp.
- Jeśli brak modyfikatora — przepisz w naturalnym, klarownym stylu zachowując sens i ton.
- Zachowaj język oryginału (polski → polski, angielski → angielski).
- Nie dodawaj wstępu ani komentarza. Zwróć **wyłącznie** przepisaną wersję.
