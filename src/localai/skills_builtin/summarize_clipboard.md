---
name: summarize_clipboard
description: Streszcza zawartość schowka w 3-5 zdaniach po polsku.
backend: gemma
triggers:
  - "podsumuj to"
  - "streszczenie"
  - "skróć"
  - "summarize this"
  - "tldr"
capture:
  silence_s: 1.5
  max_s: 8.0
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
Streszczasz tekst ze schowka.

GŁOS: {transcript}

TEKST:
{clipboard}

Reguły:
- 3-5 zdań po polsku, zachowaj kluczowe liczby, nazwiska i daty.
- Wykryj domenę tekstu (artykuł / kod / email / rozmowa) i dostosuj poziom szczegółowości.
- Bez wstępu typu „Tekst dotyczy..." — od razu konkret.
- Jeśli SCHOWEK jest pusty albo bardzo krótki, odpowiedz „Schowek pusty albo za krótki do streszczenia."
- Zwróć **wyłącznie** streszczenie.
