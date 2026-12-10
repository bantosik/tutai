# Karabiner-Elements rules for LocalAI push buttons

LocalAI's menu app listens for **F18** (dictation) and **F19** (command) —
see `buttons:` in `config.yaml` and "Push buttons" in `CLAUDE.md`.
No keyboard has those keys, so nothing else uses them; Karabiner turns a
shortcut or a mouse button into one.

Install:

```bash
cp clients/karabiner/localai.json ~/.config/karabiner/assets/complex_modifications/
```

then Karabiner-Elements → Complex Modifications → Add predefined rule →
"LocalAI push buttons" → Enable.

`localai.json` ships a keyboard test: ⌃⌥D → F18, ⌃⌥K → F19. For a mouse
button, add a manipulator with `"from": {"pointing_button": "button6"}`
(Karabiner numbers from 1: button1 left … button4 back, button5 forward)
and enable "Modify events" for the mouse under Devices.
