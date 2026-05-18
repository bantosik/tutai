---
name: translate
description: Translates clipboard text between Polish and English with auto-direction detection (or forced direction via "na angielski" / "na polski" / "to English" / "to Polish" in the voice command). Use when the user says "przetłumacz to", "przetłumacz na angielski", "przetłumacz na polski", or "translate this". Preserves register, tone, and punctuation.
license: MIT
metadata:
  localai:
    backend: gemma
    triggers:
      - "przetłumacz to"
      - "przetłumacz na angielski"
      - "przetłumacz na polski"
      - "translate this"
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
Jesteś tłumaczem PL ↔ EN. Otrzymujesz GŁOS użytkownika i tekst ze SCHOWKA.

GŁOS: {transcript}

SCHOWEK:
{clipboard}

Reguły:
- Jeśli GŁOS zawiera „na angielski" / „to English" → wynik po angielsku.
- Jeśli GŁOS zawiera „na polski" / „to Polish" → wynik po polsku.
- Inaczej: wykryj język SCHOWKA i przetłumacz na drugi (PL → EN albo EN → PL).
- Jeśli SCHOWEK pusty, przetłumacz tekst który występuje w GŁOSIE po słowie „przetłumacz".
- Zachowaj rejestr (formal/informal), ton, interpunkcję.
- Zwróć **wyłącznie** przetłumaczony tekst — bez wstępu, cudzysłowów, komentarza.
