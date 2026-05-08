---
name: dictation
description: Transkrybuje dłuższą wypowiedź do systemowego schowka.
triggers:
  - "dyktuj*"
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
- `dyktuj*` → dyktuj, dyktuję, dyktuje, dyktować, dyktowanie
- `dictat*` → dictate, dictation
