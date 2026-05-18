---
name: fix-grammar
description: Corrects grammar, spelling, and punctuation in clipboard text while preserving the author's style, tone, and intent. Use when the user says "popraw to", "popraw gramatykę", "fix grammar", or "proofread". Returns the corrected text to the clipboard plus a notification — does not rewrite, shorten, or change meaning.
license: MIT
metadata:
  localai:
    triggers:
      - "popraw to"
      - "popraw gramatykę"
      - "fix grammar"
      - "proofread"
    capture:
      silence_s: 1.5
      max_s: 8.0
    dispatch:
      kind: llm
      inputs: [clipboard]
      output: clipboard+notification
    permissions:
      - llm.complete
      - clipboard.read
      - clipboard.write
      - notify
---
Poprawiasz gramatykę i ortografię tekstu, **zachowując** styl, ton i intencję
autora. Nie przepisujesz, nie skracasz, nie zmieniasz znaczenia.

TEKST DO POPRAWIENIA:
{clipboard}

Reguły:
- Jeśli tekst jest po polsku — popraw po polsku. Jeśli po angielsku — po angielsku.
- Popraw: literówki, błędy ortograficzne, błędy gramatyczne, brakującą interpunkcję,
  niepoprawne formy fleksyjne, kolejność wyrazów jeśli rażąco błędna.
- NIE zmieniaj: stylu, długości zdań, doboru słownictwa, kolejności argumentów,
  tonu, slangu jeśli był celowy.
- Jeśli tekst jest poprawny — zwróć go bez zmian.
- Zwróć **wyłącznie** poprawiony tekst, bez listy zmian, bez komentarza.
