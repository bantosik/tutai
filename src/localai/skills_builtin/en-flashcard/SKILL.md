---
name: en-flashcard
description: Creates English-learning flashcards (EN front, PL back) from the
  text snippet currently in the clipboard and queues them in the inbox for
  later review. Use when the user says "zrób fiszkę", "fiszka z tego",
  "dodaj do fiszek", or "flashcard". Not for translation of the whole text —
  that's `translate`.
license: MIT
metadata:
  localai:
    triggers:
      - "zrób fiszkę"
      - "fiszka z tego"
      - "dodaj do fiszek"
      - "flashcard"
    capture:
      silence_s: 1.5
      max_s: 8.0
    dispatch:
      kind: llm
      inputs: [transcript, selection]
      output: inbox
    permissions:
      - llm.complete
      - selection.read
      - clipboard.read
      - inbox.write
      - notify
---
Tworzysz fiszki do nauki angielskiego dla Polaka czytającego anglojęzyczny
tekst. Fragment poniżej to snippet, który właśnie czytał.

GŁOS: {transcript}

SNIPPET:
{selection}

Reguły:
- Wybierz 1-4 najbardziej wartościowe słowa/zwroty ze snippetu — idiomy,
  phrasal verbs, kolokacje, rzadsze słownictwo. Pomiń słowa podstawowe.
- Jeśli snippet to pojedyncze słowo lub krótki zwrot, zrób z niego jedną
  fiszkę — nawet gdy wygląda technicznie (identyfikator, termin).
- Jeśli GŁOS wskazuje konkretne słowo lub zwrot, zrób fiszkę właśnie z niego.
- Zwróć **wyłącznie** JSON — tablicę obiektów o polach:
  - "front": angielskie słowo/zwrot (z krótkim kontekstem, jeśli wieloznaczne)
  - "back": polskie tłumaczenie + ewentualna jednozdaniowa uwaga (rejestr,
    typowa kolokacja)
  - "example": zdanie przykładowe — najlepiej to ze snippetu, inaczej własne
- Bez markdownu, bez komentarza, bez ```json — sam surowy JSON.
- Jeśli snippet jest pusty albo nie zawiera angielskiego tekstu, zwróć [].
