---
name: dictation
description: Transcribes long-form speech and pastes it into the system clipboard for paste into Mail/Slack/Obsidian. Use when the user says "dyktuj", "dyktować", "dictate", "start dictation", or any Whisper-mishear variant like "duktuj"/"diktuj"/"dektuj"/"tyktuj". Zero LLM in the pipeline — pure STT-to-clipboard with a lenient capture profile that tolerates mid-sentence pauses.
license: MIT
metadata:
  localai:
    triggers:
      - "dykt*"
      - "dukt*"
      - "dikt*"
      - "dekt*"
      - "tykt*"
      - "dictat*"
      - "start dictation"
    capture:
      silence_s: 4.0
      max_s: 180.0
    dispatch:
      kind: dictation
    permissions:
      - clipboard.write
      - notify
---

Aktywuje się gdy wypowiedź zaczyna się od jednego z trigger phrases.
Treść po prefiksie trafia do schowka systemowego (`pbcopy`). Zero LLM
w pipeline — czysta transkrypcja-do-schowka, idealne pod paste do
maila / Slacka / Obsidiana.

Wildcards w triggerach (`*` na końcu wyrazu rozszerza się do `\w*`):
- `dykt*` → dyktuj, dyktuję, dyktować, dyktowanie
- `dictat*` → dictate, dictation

Warianty `dukt*`/`dikt*`/`dekt*`/`tykt*` pokrywają znane mishearings
Whisper na krótkim (~2 s) audio prefixie — kolejność spółgłosek `kt`
zostaje, mylą się tylko D↔T i samogłoska. Zaobserwowane w realnym
audio użytkownika (2026-05).
