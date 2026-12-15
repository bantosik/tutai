# Karabiner-Elements rules for LocalAI push buttons

LocalAI's menu app listens for **F18** (dictation) and **F19** (command) —
see `buttons:` in `config.yaml` and "Push buttons" in `CLAUDE.md`.
No keyboard has those keys, so nothing else uses them; Karabiner turns a
shortcut or a mouse button into one.

Install, or update after editing `localai.json` (needs Karabiner-Elements
opened once, so that its config exists):

```bash
clients/karabiner/install.py --dry-run    # what it would do
clients/karabiner/install.py
```

It backs up `karabiner.json`, adds the rules to the selected profile, keeps
every rule that is not ours, fills in this repo's path, and links `~/prompts`.
Run again, it replaces our rules rather than doubling them. Options:
`--no-mouse`, `--no-right-cmd`, `--no-caps`, and `--terminal` / `--editor`
with another app's bundle id.

Setting up another Mac: [`docs/drugi-komputer.md`](../../docs/drugi-komputer.md)
(Polish, for a person) or [`AGENT.md`](AGENT.md) (for a coding agent).

Rules in `localai.json` beyond the two test shortcuts and the mouse:

- **Right ⌘ → F18.** Hold to talk, let go to finish; a tap starts a
  dictation that silence or a second tap ends. Right ⌘ no longer works as ⌘.
- **Caps layer** (Caps tapped alone = Esc):

| Caps + | Does |
|---|---|
| G / B / K | ⌘C, then skill `fix-grammar` / `explain-error` / `commit-message` via `POST /skills/run` (`run-skill.sh`); a floating panel shows progress, then the result, which is also on the clipboard |
| 1 / 2 / 3 | `~/prompts/review.md` / `plan.md` / `debug.md` to the clipboard |
| M | ⇧Tab |
| C / T / E | Claude / Ghostty / PyCharm |
| V | opens the file whose path is on the clipboard in vim, in a new Ghostty window (`open-in-vim.sh`; Ghostty only) |

`~/prompts` is a symlink to this repo's `prompts/`, made by `install.py`.

`localai.json` ships a keyboard test: ⌃⌥D → F18, ⌃⌥K → F19. For a mouse
button, add a manipulator with `"from": {"pointing_button": "button6"}`
(Karabiner numbers from 1: button1 left … button4 back, button5 forward)
and enable "Modify events" for the mouse under Devices.
