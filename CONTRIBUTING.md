# Contributing

Thanks for your interest. This is a small project, so process is light.

## Setup

```bash
git clone <repo-url>
cd localai
make install            # creates .venv, installs deps with Metal acceleration
make models             # ~64 MB: the Piper voice your config names
make doctor             # verify the machine can actually run it
```

For day-to-day development (restart commands, log locations, the launchd
dance), see [CLAUDE.md](CLAUDE.md).

## Project layout

```
src/localai/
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

A skill is a Markdown file with YAML frontmatter:

```markdown
---
name: my_skill
description: One-line description shown to the intent classifier.
backend: local              # "local" or "haiku" (Anthropic)
triggers:                   # phrases that activate this skill
  - "trigger phrase"
capture:
  silence_s: 1.5            # auto-stop after this much silence
  max_s: 12.0
dispatch:
  output: clipboard notify  # any of: clipboard, notify, speak
  params:
    max_tokens: 256
    temperature: 0.7
permissions:
  - clipboard.read
  - clipboard.write
---

System prompt for the LLM. Use `{{clipboard}}` or `{{transcript}}` as
placeholders.
```

Drop it in `~/.config/localai/skills/` to load it locally for testing.
To upstream, add the `.md` to `src/localai/skills_builtin/` and open a PR
with a short description of what it does and when you'd use it.

## Tests and lint

```bash
uv run pytest
uv run ruff check .
uv run ruff format .
```

CI runs ruff on every push. Test coverage is small today — additions
welcome, especially around the pipeline and intent classifier.

## Commits and PRs

- One logical change per PR.
- Commit messages: present-tense imperative, one line. See
  `git log --oneline` for examples.
- For non-trivial changes, open an issue first to align on approach.

## Reporting bugs

Please include:

- macOS version + chip (Intel vs Apple Silicon)
- Output of `python --version`
- Relevant lines from `/tmp/localai-app.log` and
  `/tmp/localai-server.err.log`
- Your config (`~/.config/localai/config.yaml`) with any API keys
  redacted

## Code of conduct

Be kind. Assume good faith. We follow the spirit of the
[Contributor Covenant](https://www.contributor-covenant.org/).
