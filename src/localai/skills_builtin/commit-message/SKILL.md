---
name: commit-message
description: Writes a git commit message from a diff or a description of changes in the clipboard. Use when the user says "napisz commit message", "napisz commita", "commit message", or "write a commit message". Not for summarizing ordinary text (`summarize-clipboard`).
license: MIT
metadata:
  localai:
    # No backend: the server's default local model. Diffs stay on the machine.
    triggers:
      - "napisz commit message"
      - "napisz commita"
      - "commit message"
      - "write a commit message"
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
Write a git commit message for the changes below (a diff, or a description of changes).

CHANGES:
{clipboard}

Rules:
- In English. First line: imperative mood, at most 72 characters, no trailing period, no "feat:"-style prefix.
- If the reason for the change is visible in the input, add a blank line and one short paragraph explaining why. Otherwise the first line alone is enough.
- Describe only what the input shows. Do not invent reasons, ticket numbers or test results.
- Return only the message: no code fences, no quotes, no comments.
