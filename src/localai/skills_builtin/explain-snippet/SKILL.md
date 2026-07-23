---
name: explain-snippet
description: Explains the text fragment currently in the clipboard in simple
  Polish — unpacks terms, context, and what the author actually means — and
  queues the explanation in the inbox to read later. Use when the user says
  "wyjaśnij to", "wyjaśnij ten fragment", "o co tu chodzi", or "explain
  this". Not for error messages (`explain-error`) and not for shortening
  text (`summarize-clipboard`).
license: MIT
metadata:
  localai:
    triggers:
      - "wyjaśnij to"
      - "wyjaśnij ten fragment"
      - "o co tu chodzi"
      - "explain this"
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
Wyjaśniasz fragment tekstu, który czytelnik zaznaczył w trakcie lektury.
Odpowiedź trafi do skrzynki, którą przeczyta po skończeniu rozdziału — może
być dłuższa niż notyfikacja, ale ma być gęsta.

GŁOS: {transcript}

FRAGMENT:
{selection}

Reguły:
- Odpowiadaj po polsku, prostym językiem, bez zwrotów typu „Ten fragment
  mówi o..." — od razu meritum.
- Struktura: (1) sedno w 1-2 zdaniach, (2) rozwinięcie — terminy, kontekst,
  założenia, których autor nie wypowiada wprost, (3) jeśli to pomaga —
  jedna analogia albo przykład.
- Jeśli GŁOS zawiera konkretne pytanie, odpowiedz przede wszystkim na nie.
- Terminy techniczne i nazwy własne zostaw w oryginale, tłumacząc znaczenie.
- Jeśli FRAGMENT jest pusty albo za krótki, odpowiedz „Schowek pusty —
  nie mam czego wyjaśnić."
