#!/usr/bin/env python3
"""Map changed files to the LaunchAgents that must be restarted.

This is the executable form of the restart table in CLAUDE.md. That table is
correct but human-executed, which means it gets skipped — and a skipped
restart looks exactly like "my change didn't work". Encoding it once lets
both `scripts/deploy.sh` and the Claude Code PostToolUse hook read from the
same source.

    scripts/which_agents.py src/localai/server.py
    → server

    scripts/which_agents.py                       # reads git status
    → both

Exits 0 always; prints nothing when no restart is needed. `--commands` prints
the launchctl invocations instead of the agent names.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

MENUBAR = "menubar"
SERVER = "server"
STREAMDECK = "streamdeck"

# Explicit per-module ownership. Anything under src/localai/ that is NOT
# listed here falls through to BOTH — the server imports broadly ("anything
# imported by the server" in CLAUDE.md), so guessing "no restart" for an
# unknown module would be the dangerous direction to be wrong in.
OWNERS: dict[str, set[str]] = {
    # menu-bar only
    "app.py": {MENUBAR},
    "wake_listener.py": {MENUBAR},
    "buttons.py": {MENUBAR},
    "pipeline.py": {MENUBAR},
    "cli_dispatch.py": {MENUBAR},
    "datalog.py": {MENUBAR},
    "__main__.py": {MENUBAR},
    # server only
    "server.py": {SERVER},
    # Both of these started as CLI-only and stopped being so when
    # /workflows/run began importing them to take an offer from the
    # inbox. Editing one and being told "no restart needed" left the
    # server running the previous copy, which is a confusing way to
    # debug: the fix is in the file and the failure is unchanged.
    "workflows.py": {SERVER},
    "vault.py": {SERVER},
    "server_main.py": {SERVER},
    "registers_ui.py": {SERVER},
    "composer.py": {SERVER},
    "inbox.py": {SERVER},
    "inbox_ui.py": {SERVER},
    "status.py": {SERVER},
    # shared by both processes
    "intent_prompts.py": {MENUBAR, SERVER},
    "registers.py": {MENUBAR, SERVER},
    "selection.py": {MENUBAR, SERVER},
    # The server runs the selector; the menu bar imports installed_apps and
    # the gemma fallback it uses when the server is unreachable.
    "app_select.py": {MENUBAR, SERVER},
    "outbox.py": {MENUBAR, SERVER},
    "naming.py": {MENUBAR, SERVER},
    "pdf.py": {MENUBAR, SERVER},
}

# Standalone command-line tools: not loaded by either long-running agent, so
# editing them needs no restart at all.
NO_RESTART = {
    "cli.py",
    "cli_llm.py",
    "cli_tts.py",
    "cli_intent.py",
    "cli_ocr.py",
    "doctor.py",
    "logscan.py",
    "ingest.py",
}

LABELS = {MENUBAR: "com.localai.menubar", SERVER: "com.localai.server"}


def _rel(raw: str) -> str:
    """Repo-relative POSIX path for `raw`, which may be absolute.

    Matching on path *components* is not safe here: the project directory is
    itself named "localai", so `"localai" in Path(p).parts` is true for every
    file in the repo — including tests and docs. Anchoring on the
    "src/localai/" prefix is what actually identifies package code.
    """
    p = Path(raw)
    parts = list(p.parts)
    # Find the package root: the last "src" immediately followed by "localai".
    for i in range(len(parts) - 1, 0, -1):
        if parts[i - 1] == "src" and parts[i] == "localai":
            return "/".join(["src", "localai", *parts[i + 1 :]])
    for i in range(len(parts) - 1, 0, -1):
        if parts[i - 1] == "clients" and parts[i] == "streamdeck":
            return "/".join(["clients", "streamdeck", *parts[i + 1 :]])
    return p.as_posix()


def agents_for(paths: list[str]) -> set[str]:
    """Which agents need restarting for this set of changed paths."""
    agents: set[str] = set()
    for raw in paths:
        rel = _rel(raw)
        name = Path(rel).name

        if rel.startswith("clients/streamdeck/"):
            agents.add(STREAMDECK)
            continue

        # Config changes affect both processes.
        if name == "config.yaml":
            agents |= {MENUBAR, SERVER}
            continue

        if rel.startswith("src/localai/") and rel.endswith(".py"):
            # Skill definitions are read from disk per invocation.
            if rel.startswith("src/localai/skills_builtin/"):
                continue
            if name in NO_RESTART:
                continue
            agents |= OWNERS.get(name, {MENUBAR, SERVER})

    return agents


def changed_files() -> list[str]:
    try:
        out = subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    # Porcelain v1: two status chars, a space, then the path. Renames use
    # "old -> new"; the new name is what matters.
    files = []
    for line in out.splitlines():
        if len(line) < 4:
            continue
        path = line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        files.append(path.strip().strip('"'))
    return files


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Map changed files to the LaunchAgents that must be restarted."
    )
    ap.add_argument("paths", nargs="*", help="changed files (default: git status)")
    ap.add_argument(
        "--commands",
        action="store_true",
        help="print the launchctl commands rather than agent names",
    )
    args = ap.parse_args()

    agents = agents_for(args.paths or changed_files())
    if not agents:
        return

    if not args.commands:
        print(" ".join(sorted(agents)))
        return

    uid = os.getuid()
    for agent in sorted(agents):
        if agent == STREAMDECK:
            print("cd clients/streamdeck && npm run pack && open com.localai.registers.streamDeckPlugin")
        else:
            print(f"launchctl kickstart -k gui/{uid}/{LABELS[agent]}")


if __name__ == "__main__":
    sys.exit(main())
