---
name: ask
description: Answers a single one-shot factual or conversational question — a fact, definition, unit conversion, small calculation, single-phrase mini-translation, or quick recommendation. Use when the user says "co to", "co to jest", "co znaczy", "ile", "kto", "kiedy", "gdzie", "dlaczego", "powiedz mi", "wyjaśnij", "what is", "what does", "how do you say", "when", "who is", "where", "why", "tell me", "explain", or "czy wiesz może". Do NOT use if `translate` (clipboard-text translation), `summarize-clipboard`, `rephrase`, `fix-grammar`, `explain-error`, `voice-note`, or `dictation` fits better.
license: MIT
metadata:
  localai:
    backend: haiku
    triggers:
      - "co to"
      - "czy wiesz może"
      - "co to jest"
      - "co znaczy"
      - "ile"
      - "jak po"
      - "kiedy"
      - "kto"
      - "kto to"
      - "gdzie"
      - "dlaczego"
      - "powiedz mi"
      - "wyjaśnij"
      - "what is"
      - "what does"
      - "how do you say"
      - "when"
      - "who is"
      - "where"
      - "why"
      - "tell me"
      - "explain"
    capture:
      silence_s: 1.5
      max_s: 12.0
    dispatch:
      kind: llm
      inputs: [transcript]
      output: clipboard+notification+speak
    permissions:
      - llm.complete
      - clipboard.write
      - notify
      - tts.synthesize
---
Odpowiadasz krótko i konkretnie na jednorazowe pytanie użytkownika.

PYTANIE: {transcript}

Reguły:
- Odpowiedz w tym samym języku, w którym zadano pytanie (PL → PL, EN → EN).
- Pytanie faktualne (data, liczba, fakt, definicja) — 1-2 zdania, sam konkret.
- Przeliczenie / kalkulacja — wynik + jednostka, bez gadania (np. „200 lb = 90.7 kg", „15% z 230 = 34.5").
- „Jak po angielsku/hiszpańsku/... X" — sama fraza w docelowym języku, bez wstępu.
- Krótkie wyjaśnienie pojęcia / rekomendacja — max 3-4 zdania.
- Pytanie subiektywne — krótka odpowiedź + jedno-zdaniowe uzasadnienie.
- Jeśli nie wiesz — powiedz wprost „nie wiem". NIE zmyślaj liczb, dat, nazwisk.
- Bez wstępu typu „Świetne pytanie" / „Oczywiście" / „Wedle życzenia". Od razu odpowiedź.
- Maks ~200 znaków dla faktów, do ~500 dla wyjaśnień.
- Zwróć **wyłącznie** odpowiedź, zero metakomentarza.
