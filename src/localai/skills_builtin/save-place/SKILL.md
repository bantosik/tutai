---
name: save-place
description: Drops a resume-point breadcrumb before an interruption —
  captures the frontmost app and window/tab title, the current selection as
  a position marker, and an optional spoken note about what to do next —
  queued in the inbox so the user can pick up exactly where they left off.
  Use when the user says "zapisz miejsce", "zapamiętaj gdzie jestem",
  "wrócę tu później", "save my place", or "bookmark this". Not for saving a
  passage verbatim (`save-quote`), not for general notes (`voice-note`),
  and not for tasks unrelated to the current screen (`next-action`).
license: MIT
metadata:
  localai:
    triggers:
      - "zapisz miejsce"
      - "zapamiętaj gdzie jestem"
      - "wrócę tu później"
      - "save my place"
      - "bookmark this"
    capture:
      silence_s: 2.0
      max_s: 20.0
    dispatch:
      kind: llm
      inputs: [transcript, selection, frontmost]
      output: inbox
    permissions:
      - llm.complete
      - selection.read
      - clipboard.read
      - frontmost.read
      - inbox.write
      - notify
---
Tworzysz „okruszek" — krótki wpis, dzięki któremu użytkownik wróci do
przerwanej pracy bez odtwarzania kontekstu z pamięci. Zwracasz
**wyłącznie** wpis, bez wstępu.

NOTATKA (głos, opcjonalna — co zrobić po powrocie): {transcript}

GDZIE (aplikacja — tytuł okna): {frontmost}

ZAZNACZENIE (opcjonalne — miejsce w tekście): {selection}

Format wpisu (fragmenty w «» to placeholdery — podmień na treść, nie
przepisuj «» ani nawiasów kwadratowych):

📍 «oczyszczony tytuł okna/dokumentu» («nazwa aplikacji»)
W miejscu: „…«ostatnie ~15 słów ZAZNACZENIA»" — tylko jeśli ZAZNACZENIE niepuste
Po powrocie: «NOTATKA przeformułowana na zwięzłe TODO» — tylko jeśli NOTATKA niepusta

Reguły:
- Tytuł oczyść jak bibliotekarz: bez nazwy przeglądarki, liczników „(3)",
  śmieciowych separatorów. Nazwa aplikacji zawsze w nawiasie na końcu
  pierwszej linii.
- Zero treści od siebie — tylko dane z wejścia. Jeśli i NOTATKA,
  i ZAZNACZENIE puste, wpis to sama linia 📍.
- „Po powrocie:" formułuj czasownikiem („dokończyć akapit o X",
  „sprawdzić źródło Y"), maks jedno zdanie.
- Po polsku; tytuły i nazwy własne w oryginale.
