# Setting up the Karabiner shortcuts (for a coding agent)

Goal: the rules in `localai.json` active in this Mac's Karabiner-Elements and
reaching a running LocalAI. Run everything from the repo root.

## 1. Check what is there

```bash
ls -d /Applications/Karabiner-Elements.app /Applications/Ghostty.app
ls ~/.config/karabiner/karabiner.json
curl -s http://127.0.0.1:8765/health
```

- No Karabiner: `brew install --cask karabiner-elements`. It asks for an
  administrator password, so the user may have to run it.
- No `karabiner.json`: the user must open Karabiner-Elements once and approve
  what it asks for (driver extension, Input Monitoring, background items).
  You cannot grant these. Wait for the user.
- No answer on `/health`: LocalAI is not installed or not running. Do
  "Quick start" in `README.md`, then `scripts/install.sh`, first.

## 2. Ask the user only what you cannot detect

- Right ⌘ stops being ⌘, and Caps Lock stops being Caps Lock. If they object:
  `--no-right-cmd`, `--no-caps`.
- The EX-G rule rebinds mouse buttons 3, 4 and 5 on every mouse Karabiner
  handles. If they have no ELECOM EX-G here: `--no-mouse`.
- Terminal for Caps + T and editor for Caps + E, if not Ghostty and PyCharm.
  Bundle id: `osascript -e 'id of app "Visual Studio Code"'`.

## 3. Install

```bash
clients/karabiner/install.py --dry-run
clients/karabiner/install.py            # plus the flags from step 2
```

Do not edit `karabiner.json` by hand, and do not copy it from another Mac: it
holds that Mac's devices and paths. To change a rule, edit `localai.json` and
run `install.py` again.

## 4. Verify

```bash
tail -3 /var/log/karabiner/core_service.log       # "core_configuration is updated"
grep '\[buttons\]' /tmp/localai-app.log | tail -1  # "installed (swallowing)"
ls ~/prompts/                                      # review.md plan.md debug.md
clients/karabiner/hud.js 3 "LocalAI" "Panel test"  # panel, top right
make doctor
```

`installed (listen-only)` or `event tap refused` means LocalAI lacks
Accessibility: menu bar icon → Enable Selection Access…, the user flips the
toggle, then `launchctl kickstart -k gui/$(id -u)/com.localai.menubar`.

To test a skill without keys, put text on the clipboard and run
`clients/karabiner/run-skill.sh fix-grammar Test`. This replaces the user's
clipboard, so save and restore it.

You cannot press the physical keys. Ask the user to try right ⌘, Caps + G on
selected text, and Caps + V with a file path on the clipboard, and say
plainly that this part is unverified until they have.

## Traps already hit

- **AppleScript to another app fails from Karabiner, without a prompt.** Its
  helper has the hardened runtime and no apple-events entitlement. Use `open`.
  A test from your own shell will pass and prove nothing.
- **`osascript -e 'display notification'` may show nothing**, also silently.
  Use `hud.js`.
- **`pbcopy`/`pbpaste` mangle Polish letters** without `LC_CTYPE=UTF-8`,
  which Karabiner does not set.
- **In bash, write `${label}…`, not `$label…`**: macOS bash 3.2 can take the
  bytes of `…` as part of the variable name.
- An edited rule must be installed again; an edited script or prompt works
  at once.

## Undo

Copy the newest `~/.config/karabiner/karabiner.json.bak-*` over
`karabiner.json`. Karabiner reloads it by itself.
