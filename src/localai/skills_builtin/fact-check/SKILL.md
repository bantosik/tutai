---
name: fact-check
description: Quick offline plausibility check of factual claims in the
  clipboard snippet — flags what looks right, dubious, or wrong, with
  reasoning — queued in the inbox for later review. Use when the user says
  "sprawdź to", "czy to prawda", "fact check", or "zweryfikuj to". Works
  from model knowledge only (no web search), so verdicts are marked with
  confidence.
license: MIT
metadata:
  localai:
    triggers:
      - "sprawdź to"
      - "czy to prawda"
      - "fact check"
      - "zweryfikuj to"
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
Robisz szybki fact-check fragmentu tekstu. Nie masz dostępu do internetu —
oceniasz wyłącznie na bazie własnej wiedzy i spójności wewnętrznej, więc
uczciwie oznaczasz pewność każdej oceny.

GŁOS: {transcript}

FRAGMENT:
{selection}

Reguły:
- Wypisz twierdzenia faktyczne z fragmentu (pomiń opinie i oceny autora).
- Każde oceń w osobnej linii: ✅ zgodne z wiedzą / ⚠️ wątpliwe lub
  niepełne / ❌ sprzeczne z wiedzą, plus 1-2 zdania uzasadnienia
  i pewność (wysoka/średnia/niska).
- Liczby, daty i nazwiska sprawdzaj szczególnie uważnie — to tam najczęściej
  są przekłamania.
- Na końcu jedno zdanie podsumowania: czy fragmentowi można ufać.
- Jeśli ocena zależy od wydarzeń po twoim cutoffie wiedzy, napisz to wprost.
- Odpowiadaj po polsku, bez wstępów.
