---
name: voice_note
description: Zapisuje dyktowaną notatkę głosową do macOS Notes.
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
