#!/usr/bin/env python3
"""Install the LocalAI rules into this Mac's Karabiner-Elements config.

    clients/karabiner/install.py --dry-run
    clients/karabiner/install.py [--no-mouse] [--no-right-cmd] [--no-caps]
                                 [--terminal BUNDLE_ID] [--editor BUNDLE_ID]

Writes into the selected profile of ~/.config/karabiner/karabiner.json, after
a timestamped backup next to it. Rules that are not ours are left as they are,
and running it again replaces ours instead of adding them twice. Karabiner
notices the change by itself. Standard library only, Python 3.9+.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
RULES = HERE / "localai.json"
CLI = Path("/Applications/Karabiner-Elements.app/Contents/Helpers/karabiner_cli")

# What localai.json is written with, replaced by this machine's values.
DEFAULT_REPO = "~/projects/localai"
DEFAULT_TERMINAL = "com.mitchellh.ghostty"
DEFAULT_EDITOR = "com.jetbrains.pycharm"

# The mouse the EX-G rule was written for (ELECOM). Karabiner ignores mice
# until told otherwise.
MOUSE = {
    "identifiers": {"is_pointing_device": True, "product_id": 251, "vendor_id": 1390},
    "ignore": False,
}


def key(description: str) -> str:
    """The part of a rule's description that stays put when we reword it."""
    return description.split("→")[0].split(";")[0].strip()


def load_rules(args: argparse.Namespace) -> list[dict]:
    rules = json.loads(RULES.read_text(encoding="utf-8"))["rules"]
    skip = [
        prefix
        for prefix, off in (
            ("EX-G:", args.no_mouse),
            ("LocalAI: right ⌘", args.no_right_cmd),
            ("Caps layer:", args.no_caps),
        )
        if off
    ]
    rules = [r for r in rules if not any(r["description"].startswith(p) for p in skip)]

    home = str(Path.home())
    repo = str(REPO)
    if repo.startswith(home + "/"):
        repo = "~" + repo[len(home):]
    if any(c in repo for c in " '\"$`\\"):
        sys.exit(f"The repo path must not contain spaces or quotes: {repo}")
    for rule in rules:
        for manipulator in rule["manipulators"]:
            for event in manipulator.get("to", []):
                command = event.get("shell_command")
                if command is None:
                    continue
                command = command.replace(DEFAULT_REPO + "/", repo + "/")
                if command == f"open -b {DEFAULT_TERMINAL}":
                    command = f"open -b {args.terminal}"
                elif command == f"open -b {DEFAULT_EDITOR}":
                    command = f"open -b {args.editor}"
                event["shell_command"] = command
    return rules


def link_prompts(dry_run: bool) -> None:
    link, target = Path.home() / "prompts", REPO / "prompts"
    if link.exists() and link.resolve() == target.resolve():
        print(f"✓ {link} → {target}")
    elif link.exists() or link.is_symlink():
        print(f"! {link} already exists and is not this repo's prompts/. Left alone;")
        print("  Caps + 1/2/3 read review.md, plan.md and debug.md from it.")
    else:
        if not dry_run:
            link.symlink_to(target)
        print(f"✓ linked {link} → {target}")


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="say what would change, write nothing")
    parser.add_argument("--no-mouse", action="store_true", help="skip the ELECOM EX-G mouse rule")
    parser.add_argument("--no-right-cmd", action="store_true", help="keep right ⌘ as ⌘")
    parser.add_argument("--no-caps", action="store_true", help="keep Caps Lock as Caps Lock")
    parser.add_argument("--terminal", default=DEFAULT_TERMINAL, help="bundle id for Caps + T")
    parser.add_argument("--editor", default=DEFAULT_EDITOR, help="bundle id for Caps + E")
    args = parser.parse_args()

    config = Path.home() / ".config/karabiner/karabiner.json"
    if not config.exists():
        sys.exit(
            f"{config} does not exist. Install Karabiner-Elements "
            "(brew install --cask karabiner-elements), open it once, grant what it "
            "asks for, then run this again."
        )
    data = json.loads(config.read_text(encoding="utf-8"))
    profiles = data.get("profiles") or []
    profile = next((p for p in profiles if p.get("selected")), profiles[0] if profiles else None)
    if profile is None:
        sys.exit(f"{config} has no profile. Open Karabiner-Elements once, then retry.")

    ours = load_rules(args)
    ours_keys = {key(r["description"]) for r in json.loads(RULES.read_text(encoding="utf-8"))["rules"]}
    current = profile.setdefault("complex_modifications", {}).setdefault("rules", [])
    kept = [r for r in current if key(r.get("description", "")) not in ours_keys]
    profile["complex_modifications"]["rules"] = kept + ours
    if not args.no_mouse:
        devices = profile.setdefault("devices", [])
        if not any(d.get("identifiers") == MOUSE["identifiers"] for d in devices):
            devices.append(MOUSE)

    print(f"Profile: {profile.get('name', '?')}; {len(kept)} other rule(s) kept")
    for rule in ours:
        print(f"✓ {rule['description']}")
    link_prompts(args.dry_run)
    if args.dry_run:
        print("Dry run: nothing written.")
        return 0

    backup = config.with_name(f"karabiner.json.bak-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(config, backup)
    temp = config.with_name("karabiner.json.new")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=4), encoding="utf-8")
    shutil.copymode(config, temp)
    os.replace(temp, config)
    print(f"✓ wrote {config}\n  backup: {backup}")

    if CLI.exists():
        subprocess.run([str(CLI), "--lint-complex-modifications", str(RULES)], check=False)
    for name, bundle in (("Caps + T", args.terminal), ("Caps + E", args.editor)):
        if args.no_caps:
            break
        found = subprocess.run(
            ["mdfind", f"kMDItemCFBundleIdentifier == '{bundle}'"],
            capture_output=True, text=True, check=False,
        ).stdout.strip()
        if not found:
            print(f"! {name}: no app with bundle id {bundle} found on this Mac")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
