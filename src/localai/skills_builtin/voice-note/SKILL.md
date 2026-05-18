---
name: voice-note
description: Saves a dictated voice note to macOS Notes with a "Voice note YYYY-MM-DD HH:MM" title. Use when the user says "zanotuj", "zanotuj że X", "zapisz notatkę", "do inboxa", "note this", or "save note", or otherwise asks to capture a thought to Notes. Uses the lenient capture profile (silence 4 s, max 180 s) so think-pauses mid-utterance don't truncate the note.
license: MIT
metadata:
  localai:
    triggers:
      - "zanotuj"
      - "zanotuj że"
      - "zapisz notatkę"
      - "zapisz notatke"
      - "do notatek"
      - "do inboxa"
      - "note this"
      - "save note"
    capture:
      silence_s: 4.0
      max_s: 180.0
    dispatch:
      kind: note
    permissions:
      - notes.create
      - notify
---

Aktywuje się gdy wypowiedź zaczyna się od jednego z trigger phrases.
Treść po prefiksie trafia do Notes.app jako nowa notatka z tytułem
`Voice note YYYY-MM-DD HH:MM`.

Lenient capture profile (silence 4 s, max 180 s) pozwala na pauzy
i zająknięcia podczas dyktowania — w przeciwieństwie do default
profile (silence 1.2 s) który ucina mid-sentence.

Konwencja `że`/`that` po triggerze jest stripowana automatycznie:
„Zanotuj że trzeba kupić mleko" → body „trzeba kupić mleko".
