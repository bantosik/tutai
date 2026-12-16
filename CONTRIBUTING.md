# Contributing

Thanks for your interest. This is a small project, so process is light.

## Setup

```bash
git clone <repo-url>
cd tutai
make install            # creates .venv, installs deps with Metal acceleration
make models             # ~64 MB: the Piper voice your config names
make doctor             # verify the machine can actually run it
```

For day-to-day development (restart commands, log locations, the launchd
dance), see [CLAUDE.md](CLAUDE.md).

## Project layout

```
src/tutai/
├── app.py             # menu-bar UI (rumps)
├── server.py          # FastAPI backend (STT/LLM/TTS/intent)
├── pipeline.py        # voice-command orchestration
├── wake_listener.py   # always-on listener
├── skills.py          # skill loader + dispatch
├── cli_*.py           # CLI entry points
└── skills_builtin/    # built-in skills (markdown + frontmatter)

docs/                  # architecture / pipeline deep-dives
tests/                 # pytest
scripts/               # install / uninstall / model download
```

## Adding a skill

A skill is a folder holding a `SKILL.md`: YAML frontmatter, then the prompt.

```markdown
---
name: shout
description: Rewrites the clipboard text in capitals. Use when the user says "shout this".
metadata:
  tutai:
    backend: gemma            # gemma (small local model), default (main local
                              # model) or haiku (Anthropic's cloud, needs a key)
    triggers:
      - "shout this"
    capture:
      silence_s: 1.5          # stop after this much silence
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
Rewrite this text in capitals. Return only the result.

{clipboard}
```

Save it as `~/.tutai/skills/shout/SKILL.md`; Tutai picks it up within
seconds, without a restart. The description matters: it is what the
model reads to decide whether a spoken command means this skill.

To contribute one, put the folder in `src/tutai/skills_builtin/` and open a
PR that says what it does and when you would use it. The full format is in
[`docs/SKILL_MD_SPEC.md`](docs/SKILL_MD_SPEC.md).

## Tests and lint

```bash
make check    # lint and the fast tests, about a second
make ci       # everything GitHub runs: lint, all tests, types
```

CI runs `make ci`'s script on every push to `main` and every pull request.

## Commits and PRs

- One logical change per PR.
- Commit messages: present-tense imperative, one line. See
  `git log --oneline` for examples.
- For non-trivial changes, open an issue first to align on approach.

## Reporting bugs

Please include:

- macOS version + chip (Intel vs Apple Silicon)
- Output of `python --version`
- Relevant lines from `/tmp/tutai-app.log` and
  `/tmp/tutai-server.err.log`
- Your config (`~/.config/tutai/config.yaml`) with any API keys
  redacted

## Code of conduct

Be kind. Assume good faith. We follow the spirit of the
[Contributor Covenant](https://www.contributor-covenant.org/).
