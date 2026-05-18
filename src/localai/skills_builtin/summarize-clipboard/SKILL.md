---
name: summarize-clipboard
description: Summarizes clipboard contents in 3-5 sentences of Polish prose, preserving key numbers, names, and dates. Use when the user says "podsumuj to", "streszczenie", "skróć", "summarize this", or "tldr". For bulleted key-point extraction instead of flowing prose, use `key-points`.
license: MIT
metadata:
  localai:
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
