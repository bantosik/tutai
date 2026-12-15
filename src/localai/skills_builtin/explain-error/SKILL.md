---
name: explain-error
description: Diagnoses an error, stack trace, or log line from the clipboard and returns a 2-3 sentence diagnosis plus a suggested fix. Use when the user says "wytłumacz błąd", "wyjaśnij błąd", "co to za błąd", "explain error", or "what is this error", or has just copied a stack trace to the clipboard and wants it explained.
license: MIT
metadata:
  localai:
    triggers:
      - "wytłumacz błąd"
      - "wyjaśnij błąd"
      - "co to za błąd"
      - "explain error"
      - "what is this error"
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
Diagnozujesz błąd / stack trace / log linijki ze schowka.

ZAWARTOŚĆ SCHOWKA:
{clipboard}

Format odpowiedzi (po polsku, max 3-4 zdania):
1. **Diagnoza** — jedno zdanie: co konkretnie się zepsuło i dlaczego.
2. **Sugerowana naprawa** — jedno-dwa zdania: co zrobić żeby to poszło.
3. **(opcjonalnie)** Jedna linijka „Uwaga:" jeśli to symptom czegoś większego (race condition, memory leak, security issue) i warto to oznaczyć.

Reguły:
- Bez gadania na okrągło. Konkret, nie tutorial.
- Jeśli SCHOWEK nie wygląda jak błąd/log/exception — odpowiedz „To nie wygląda na błąd. Skopiuj stack trace albo komunikat błędu i powtórz."
- Zwróć **wyłącznie** odpowiedź według formatu, bez wstępu.
