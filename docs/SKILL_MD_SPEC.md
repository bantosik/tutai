# SKILL.md Specification — Migration & Extension Brief for localai

This document is a self-contained brief for a coding agent. It has two goals:

1. Make the localai skill system **compatible with the Agent Skills open
   standard** (SKILL.md format) so that skills authored for localai also work
   in Claude Code, the Claude Agent SDK, Codex, Cursor, Copilot, Gemini CLI,
   OpenClaw, and any other compliant runtime.
2. Extend localai with first-class support for **shell-class skills** —
   skills that invoke shell commands or scripts, declare dependencies on
   external binaries, and run inside an OS-level sandbox. This is what makes
   skills like `youtube-subs` (yt-dlp wrapper), `image-resize` (ffmpeg
   wrapper), or any future tool integration possible without sacrificing
   safety.

The strategy is: **standard fields stay at the top level of frontmatter, localai-
specific fields move under `metadata.localai.*`**. Both harnesses parse the same
file; each ignores fields it doesn't understand. This is exactly how the
ecosystem already handles divergence (Claude Code's `allowed-tools`, OpenClaw's
`metadata.openclaw.*`, Codex's `agents/openai.yaml`).

Sections 5.3, 5.4, and 5.5 define the execution-surface, dependency, and
sandbox extensions. Section 7.2 is a complete worked example
(`youtube-subs`) that exercises all three. Section 6 lays out the migration
tasks in dependency order — Tasks 3b and 3c (dep resolution and sandbox
enforcement) are prerequisites for shipping any `kind: shell` skill.

---

## 1. Authoritative sources

- Open standard: <https://agentskills.io/specification>
- Spec repo (Markdown source): <https://github.com/agentskills/agentskills>
- Reference validator: `skills-ref` (Python, in spec repo)
- Anthropic reference skills (production examples): <https://github.com/anthropics/skills>
- Claude Agent SDK (Python, MIT): <https://github.com/anthropics/claude-agent-sdk-python>

If anything in this brief conflicts with the live spec at agentskills.io,
the live spec wins. Fetch it if in doubt.

---

## 2. Skill directory structure

A skill is a directory whose name matches the frontmatter `name`:

```
skill-name/
├── SKILL.md       # REQUIRED — metadata + instructions
├── scripts/       # optional — executable code (py, sh, js, etc.)
├── references/    # optional — long-form docs loaded on demand
└── assets/        # optional — templates, images, data files
```

Constraints:
- `SKILL.md` filename is exact and case-sensitive.
- The three optional subdirectories are the canonical set. Other directories
  are allowed but won't be recognised by tooling that scans by convention.
- File reference paths inside SKILL.md are relative to the skill root and
  should stay one level deep.

---

## 3. SKILL.md file format

A SKILL.md is YAML frontmatter (delimited by `---` on its own line at the very
start, and another `---` line to close) followed by a Markdown body.

```markdown
---
name: skill-name
description: What it does and when to use it.
---

# Body in Markdown, no format restrictions.
```

### 3.1 Required frontmatter fields

| Field         | Constraints                                                                                      |
|---------------|--------------------------------------------------------------------------------------------------|
| `name`        | 1–64 chars. Regex: `^[a-z0-9]+(-[a-z0-9]+)*$`. No leading/trailing hyphens, no `--`. Must match the parent directory name exactly. |
| `description` | 1–1024 chars. Plain string. Should describe **both what the skill does and when to invoke it**. Include keywords agents would route on. Avoid `<` and `>` (can inject into system prompts). |

### 3.2 Optional frontmatter fields (defined by the spec)

| Field           | Constraints                                                                                      |
|-----------------|--------------------------------------------------------------------------------------------------|
| `license`       | Short string. SPDX identifier recommended (e.g. `MIT`, `Apache-2.0`).                            |
| `compatibility` | ≤ 500 chars. Free text describing environment requirements (binaries, network, OS, runtimes).    |
| `metadata`      | Map of string → string (or nested maps). Vendor namespaces live here (`metadata.localai.*` etc.) |
| `allowed-tools` | **Experimental.** Space-delimited string of tool names or tool patterns (e.g. `Bash(git:*) Read Grep`). Honoured by Claude Code and OpenClaw; silently ignored elsewhere. |

### 3.3 Body conventions

- No mandatory structure. Whatever helps the agent perform the task.
- Recommended sections: when_to_use (if not fully covered in description),
  step-by-step instructions, examples of input → expected output, edge cases.
- Keep under ~500 lines / ~5000 tokens. Push detail into `references/`.
- Use relative paths to reference bundled files: `See [reference](references/REFERENCE.md)`,
  `Run scripts/extract.py`.

### 3.4 Progressive disclosure (how runtimes load a skill)

1. **Metadata** (~100 tokens per skill) — `name` + `description` from every
   discovered skill, loaded at startup. This is what triggering routes on.
2. **Body** — full SKILL.md content, loaded into context only when the skill
   is activated.
3. **Bundled resources** (`scripts/`, `references/`, `assets/`) — loaded or
   executed on demand from instructions in the body.

This is why the description is load-bearing: it's the only thing visible
during routing.

---

## 4. Discovery locations

Skills are discovered from filesystem locations chosen by the host runtime:

| Host                   | User scope                     | Project scope                |
|------------------------|--------------------------------|------------------------------|
| Claude Code / Agent SDK| `~/.claude/skills/`            | `.claude/skills/`            |
| Codex CLI              | `~/.codex/skills/`             | `.codex/skills/`             |
| OpenClaw               | `~/.openclaw/skills/`          | `.openclaw/skills/`          |
| localai (proposed)     | `~/.localai/skills/`           | `.localai/skills/`           |

**Recommendation for localai:** support symlinking from `.localai/skills/` to
`.claude/skills/` (and vice versa) so one source tree feeds multiple hosts.

---

## 5. The localai-specific extension

localai's existing frontmatter uses fields the spec doesn't know about
(`triggers`, `capture`, `dispatch`, `permissions`). These move under
`metadata.localai` to keep the file spec-compliant:

```yaml
---
name: explain-error
description: Diagnoses errors / stack traces / logs from clipboard. Use when the user asks "wytłumacz błąd", "co to za błąd", "explain error", or pastes a stack trace.
license: MIT
metadata:
  localai:
    triggers:
      - "wytłumacz błąd"
      - "wyjaśnij błąd"
      - "co to za błąd"
      - "explain error"
      - "what is this error"
    capture:
      silence_s: 1.5
      max_s: 8.0
    dispatch:
      kind: llm
      inputs: [clipboard]
      output: notification
    permissions:
      - llm.complete
      - clipboard.read
      - notify
---
```

Naming rule: **everything under `metadata.localai` is localai-private**. Other
runtimes ignore the whole subtree. Don't put localai logic under top-level
keys — that would either pollute the spec namespace or get stripped by strict
validators.

### 5.1 Naming change

The spec requires `name` to match the regex `^[a-z0-9]+(-[a-z0-9]+)*$` and
match the parent directory. localai's current `explain_error` (snake_case)
should become `explain-error` (kebab-case) on disk and in frontmatter.

If backwards compatibility matters, the harness can keep accepting underscores
internally but normalise to hyphens at the file-system boundary.

### 5.2 Description rewrite

localai's current description ("Wyjaśnia błąd / stack trace / log ze schowka...")
is fine but spec-style descriptions also encode **when to use**. Fold the
trigger phrases into the description so the field carries its weight during
LLM-based routing. Keep the `triggers` array under `metadata.localai` for
exact-match dispatch in localai's own harness.

### 5.3 Execution surfaces (`dispatch.kind`)

The `dispatch.kind` field declares which execution surface the harness must
provide when this skill is active. This is **load-bearing** for the harness:
it determines which tools the skill can call, which sandbox config applies,
and whether dependency checks are required at load time.

Supported values:

| `kind`   | What it means                                                                              | Sandbox needed? | Deps allowed? |
|----------|--------------------------------------------------------------------------------------------|-----------------|---------------|
| `llm`    | Single LLM call. Body is the prompt; inputs are interpolated; output is text/notification. | No              | No            |
| `shell`  | Shell command(s) invoked by the harness. Command pattern in body or `dispatch.command`.    | Yes             | Yes           |
| `python` | Python script in `scripts/` invoked by the harness.                                        | Yes             | Yes           |
| `agent`  | Full agentic loop with LLM + tools (Bash/Read/Write). Body is instructions for the agent.  | Yes             | Yes           |

Notes:

- `kind: llm` is the cheapest path. No subprocess, no sandbox, no dep check.
  All current localai skills are `kind: llm`.
- `kind: shell` and `kind: python` are **deterministic execution** — the
  command or script is fixed, the LLM is not in the loop at run time. Use
  when the operation is well-defined and you want microsecond predictability.
- `kind: agent` is **non-deterministic execution** — the harness hands the
  body to an LLM and lets it choose what to run. Use when the operation
  branches on user input or runtime conditions. This is what Claude Code
  does for every skill; localai uses it as one option among several.

The execution surface is a runtime concern. The body of a `kind: shell` skill
can still document the command in natural language for a future `kind: agent`
fork of the same skill — they share the same SKILL.md if written carefully.

### 5.4 Dependency declarations (`requires` + `install`)

Skills with `kind: shell`, `python`, or `agent` typically need binaries or
packages on the host. The spec deliberately doesn't standardise this
(`compatibility` is free-text). localai adopts a declarative manifest under
`metadata.localai.requires` and `.install`, modeled on OpenClaw.

```yaml
metadata:
  localai:
    requires:
      bins: [yt-dlp, ffmpeg]      # binaries that must be on PATH
      env: [LOCALAI_OUTPUT_DIR]   # env vars that must be set
      python: ">=3.10"            # optional Python version constraint
    install:
      - kind: uv
        package: yt-dlp
        bins: [yt-dlp]
        # isolated: true is the default for uv
      - kind: brew
        formula: ffmpeg
        bins: [ffmpeg]
        isolated: false           # explicit: not isolatable, will pollute
      - kind: apt
        package: ffmpeg
        bins: [ffmpeg]
        isolated: false
```

Semantics:

- `requires.bins` — every entry must resolve via `which` (or equivalent) at
  skill **load time**, not invocation time. If any is missing, the harness
  surfaces the gap immediately, not during a voice command.
- `requires.env` — every entry must be non-empty in the harness's
  environment at load time. Missing env vars block activation.
- `requires.python` — PEP 440 version constraint against the harness's
  Python interpreter (the one running localai itself). Use sparingly;
  prefer pinning Python at the harness level.
- `install` — array of resolution steps. The harness picks the first step
  whose `kind` is supported on the current OS (e.g. `brew` on macOS,
  `apt` on Debian/Ubuntu, `uv`/`pip` everywhere). After running an install
  step, the harness re-checks `requires.bins` to confirm success.

Supported `install.kind` values:

| `kind`   | Fields                | Default `isolated` | Notes                                                    |
|----------|-----------------------|--------------------|----------------------------------------------------------|
| `uv`     | `package`, `bins`     | `true`             | Per-tool venv under `$LOCALAI_TOOL_DIR`. **Preferred.**  |
| `pipx`   | `package`, `bins`     | `true`             | Equivalent to uv. Use if uv isn't available.             |
| `pip`    | `package`, `bins`     | `false`            | `pip install --user`. Pollutes `~/.local/`.              |
| `brew`   | `formula`, `bins`     | `false` (locked)   | macOS/Linuxbrew. Cannot be isolated reliably.            |
| `apt`    | `package`, `bins`     | `false` (locked)   | Debian/Ubuntu. Requires sudo. Cannot be isolated.        |
| `npm`    | `package`, `bins`     | `false` (locked)   | Global npm install. Avoid if possible.                   |
| `system` | `package`, `bins`     | `false` (locked)   | Generic "user must install this themselves" placeholder. |

The `isolated` field is overridable for `uv`, `pipx`, and `pip` only (a
skill author who wants to deliberately install globally via uv can set
`isolated: false`). For brew/apt/npm/system the field is locked — declaring
`isolated: true` on these kinds is a validation error, because the harness
cannot honour it.

**Critical rule:** the harness **must not** silently run install steps on
first use of a skill. The failure mode where a 1.5-second voice command
spawns a 30-second pip install with no feedback is worse than a one-time
"this skill needs yt-dlp — install? [Y/n]" prompt at skill load time. Install
is a separate phase from activation. Always.

If `requires` is satisfied, no install step runs. If not, the harness asks
the user once, runs the resolution, and re-checks. If still failing, the
skill is marked inactive and a clear error surfaces in the UI (notification,
voice response, or both).

#### 5.4.1 Persistence semantics

Installed binaries persist on the host filesystem across:

- Skill invocations (always)
- Harness restarts (always)
- System reboots (always)

…until the user explicitly uninstalls them. Installation is a one-time
setup, not a per-invocation operation. Concretely:

| Install kind | Where the binary lives                                        |
|--------------|---------------------------------------------------------------|
| `uv` (isolated)  | `${LOCALAI_TOOL_DIR}/<tool>/.venv/` + shim in `${LOCALAI_TOOL_DIR}/bin/` |
| `pipx` (isolated)| `~/.local/share/pipx/venvs/<tool>/` + shim in `~/.local/bin/`           |
| `pip --user`     | `~/.local/bin/<tool>` (no venv, deps go to `~/.local/lib/pythonX.Y/`)   |
| `brew`           | `/opt/homebrew/bin/<tool>` (Apple Silicon) or `/usr/local/bin/`         |
| `apt`            | `/usr/bin/<tool>` or `/usr/local/bin/<tool>`                            |

The harness caches the resolved binary paths for the lifetime of its
process. A `localai doctor` command forces re-validation (use after manual
uninstalls). Do **not** re-run `shutil.which` for every skill on every
routing decision — for 20+ skills with multiple bins each, this adds up.

#### 5.4.2 The `LOCALAI_TOOL_DIR` convention

To keep localai-installed tools out of the user's global PATH, isolated
installs target a localai-owned directory:

```
LOCALAI_TOOL_DIR = ${HOME}/.localai/tools   # default; overridable by env var
```

Layout under this directory:

```
~/.localai/tools/
├── bin/                # shims/symlinks for every isolated tool
│   ├── yt-dlp          # → ../yt-dlp/.venv/bin/yt-dlp
│   └── pandoc          # → (if installed via uv)
├── yt-dlp/
│   └── .venv/          # uv-managed venv, pinned Python deps
└── pandoc/
    └── .venv/
```

Implementation:

- `kind: uv` runs `UV_TOOL_DIR=${LOCALAI_TOOL_DIR} uv tool install <package>`.
  uv handles the venv creation and shim generation automatically.
- `kind: pipx` runs `PIPX_HOME=${LOCALAI_TOOL_DIR} PIPX_BIN_DIR=${LOCALAI_TOOL_DIR}/bin pipx install <package>`.
- `kind: pip` with `isolated: true` is **rejected** by the harness with a
  validation error. Bare `pip install --user` doesn't support per-tool
  isolation; if you want isolation, use `uv` or `pipx`.

Blowing away the entire localai tool installation is `rm -rf
~/.localai/tools`. Non-isolated installs (brew, apt) are out of scope for
this cleanup — they're system-level and must be uninstalled via their
native package manager.

#### 5.4.3 Sandbox PATH composition

When the harness launches a sandboxed subprocess for a `kind: shell` or
`kind: python` skill, it composes the `PATH` env var explicitly. The
default composition:

```
PATH = ${LOCALAI_TOOL_DIR}/bin : /usr/bin : /bin
```

`${LOCALAI_TOOL_DIR}/bin` goes **first** so that a localai-installed
`yt-dlp` wins over a user-installed `yt-dlp` elsewhere on PATH. This is
deliberate — a skill that declares `yt-dlp 2025.05.01` via `kind: uv`
should not silently get the user's `yt-dlp 2024.12.01` from `~/.local/bin/`
because that path happened to come first.

`~/.local/bin` and other user-controlled paths are **excluded** from the
sandbox PATH by default. Skills that need a non-isolated tool must declare
it explicitly via a non-isolated install kind (`brew`, `apt`, `system`),
and the harness adds the appropriate system path to the sandbox PATH at
exec time.

**Optional further isolation (per-skill PATH):** instead of exposing the
whole `${LOCALAI_TOOL_DIR}/bin` directory, the harness can build a
skill-specific symlink farm in `/tmp/localai-${SKILL_NAME}/bin/` containing
only the binaries declared in `requires.bins`. This means a compromised
`youtube-subs` can't reach for `jq` even if jq is installed for another
skill. Cost: small extra setup time per invocation. Recommended for skills
that process untrusted input (file parsers, network handlers); optional
for skills with fully constrained inputs like a hardcoded yt-dlp template.

### 5.5 Sandboxing model

`kind: shell`, `python`, and `agent` skills run subprocesses. Those
subprocesses must be sandboxed by default. The sandbox config lives at
`metadata.localai.sandbox`:

```yaml
metadata:
  localai:
    sandbox:
      writable_paths:
        - "${LOCALAI_OUTPUT_DIR}"
        - "/tmp/localai-${SKILL_NAME}"
      readable_paths:
        - "${HOME}/Documents"
      network:
        allow:
          - youtube.com
          - googlevideo.com
          - "*.googlevideo.com"
      timeout_s: 300
```

Semantics:

- **`writable_paths`** — the *only* paths the subprocess can write to.
  Variable substitution from env vars (`${LOCALAI_OUTPUT_DIR}`) and built-in
  tokens (`${SKILL_NAME}`, `${HOME}`). All other writes fail.
- **`readable_paths`** — additional read access beyond the skill's own
  directory. Omit if not needed; reading from the skill bundle itself is
  always allowed.
- **`network.allow`** — hostname allowlist for outbound connections. The
  harness intercepts DNS or uses a proxy; supports glob (`*.example.com`).
  Empty/missing list = no network. Use `["*"]` only with explicit reason.
- **`timeout_s`** — wall-clock budget for the subprocess. Hard-kill on
  expiry. Default 60s if unset.

Implementation primitives (the harness picks based on OS):

| OS         | Primitive                                                                              |
|------------|----------------------------------------------------------------------------------------|
| macOS      | `sandbox-exec` with generated Seatbelt profile (same primitive Claude Code uses)       |
| Linux      | `bubblewrap` (`bwrap`) with bind mounts + `--unshare-net` and a hostname proxy         |
| Windows    | Not yet specified — run unsandboxed with a warning, or require WSL2                    |

The `@anthropic-ai/sandbox-runtime` npm package can be used as the underlying
implementation if the harness wants to outsource the platform-specific
primitives. It's MIT-licensed and explicitly designed to sandbox arbitrary
subprocesses, not just Claude Code's.

**The mount is the security boundary, not the YAML.** Sandbox config in
frontmatter is a *declaration* of intent that the harness enforces via OS
primitives. Don't conflate the two — a skill with `network.allow: [*]` and
broad `writable_paths` is sandboxed in name only. The harness should warn
when a skill declares overly broad sandbox config.

#### Staging vs publish: when the sandbox can't see the output dir

For some skills, the user wants output written to a real filesystem
location outside the sandbox (e.g. `~/Videos` for yt-dlp downloads). Two
patterns:

1. **Direct mount** (recommended for desktop use): add the target directory
   to `writable_paths`. The subprocess writes there directly. This is
   Cowork's model — the mount is the blast radius. Simple, no extra step.

2. **Staging + publish** (recommended when the target is sensitive or
   shared): subprocess writes to `/tmp/localai-${SKILL_NAME}/`, then a
   harness-level post-step (`dispatch.publish_to`) moves files to the real
   target with user confirmation. This is Claude Code's `/mnt/user-data/outputs`
   model. Adds latency, but the publish step is a known narrow action that
   the harness fully controls.

For yt-dlp into `~/Videos`, direct mount is fine — the user explicitly
opted in by configuring `LOCALAI_OUTPUT_DIR=~/Videos`, and the network
allowlist already constrains what content can land there.

---

## 6. Migration tasks for the coding agent

Execute these in order. Each is a discrete commit.

### Task 1: Filesystem layout

For each existing localai skill:
1. Create a directory named after the skill (kebab-case) under
   `skills/` (or wherever the project keeps them).
2. Move the existing skill content into `SKILL.md` inside that directory.
3. Leave room for optional `scripts/`, `references/`, `assets/` siblings.

### Task 2: Frontmatter migration

For each `SKILL.md`:
1. Ensure `name` matches the directory name and the kebab-case regex.
2. Rewrite `description` to include both what and when (≤ 1024 chars).
3. Move `triggers`, `capture`, `dispatch`, `permissions` (and any future
   localai-specific keys) under `metadata.localai`.
4. Add `license` if known.
5. Validate that no `<` or `>` characters appear in frontmatter values.

### Task 3: Harness changes (discovery + parsing)

Update the localai harness to:
1. Discover skills by walking `~/.localai/skills/*/SKILL.md` and
   `<project>/.localai/skills/*/SKILL.md`.
2. Parse YAML frontmatter using a standard parser (PyYAML, ruamel.yaml).
3. Read `name`, `description` from the top level; read
   `triggers`, `capture`, `dispatch`, `permissions`, `requires`, `install`,
   `sandbox` from `metadata.localai`.
4. Fail loudly if a SKILL.md is missing required fields, with a pointer to
   <https://agentskills.io/specification>.

### Task 3b: Dependency resolution

At skill load time (not invocation time), for every skill with `requires`:
1. Resolve `requires.bins` via `shutil.which` (or equivalent), checking
   `${LOCALAI_TOOL_DIR}/bin` first, then system paths. Resolve
   `requires.env` via `os.environ`. Resolve `requires.python` via
   `packaging.version` against the harness's interpreter.
2. Cache resolved binary paths for the lifetime of the harness process.
   Expose a `localai doctor` command that forces re-validation.
3. If anything is missing and `install` is present, prompt the user once:
   "Skill `<name>` needs `<missing>`. Install via `<install kind>`
   (isolated: <true|false>)? [Y/n]". Include the `isolated` flag in the
   prompt so the user can make an informed decision.
4. On approval, run the first `install` step whose `kind` is supported on
   the current OS. Re-check `requires` afterwards.
5. On rejection or persistent failure, mark the skill **inactive**. Don't
   crash the harness, don't retry on every invocation. Surface the inactive
   state in `/doctor`-equivalent UI.
6. Reject any skill that declares `kind: pip` with `isolated: true` — bare
   pip doesn't support per-tool isolation. Surface a validation error
   pointing to `uv` or `pipx`.
7. Reject any skill that declares `isolated: true` on a kind where it's
   locked (brew, apt, npm, system).

Install commands per `kind`:
- `uv` (isolated, default) → `UV_TOOL_DIR=${LOCALAI_TOOL_DIR} uv tool install <package>`
- `uv` (isolated: false)   → `uv tool install <package>` (lands in user's default uv tool dir)
- `pipx` (isolated)        → `PIPX_HOME=${LOCALAI_TOOL_DIR} PIPX_BIN_DIR=${LOCALAI_TOOL_DIR}/bin pipx install <package>`
- `pip`                    → `pip install --user --break-system-packages <package>`
- `brew`                   → `brew install <formula>`
- `apt`                    → `sudo apt-get install -y <package>` (prompt for sudo separately)
- `npm`                    → `npm install -g <package>`

Default `LOCALAI_TOOL_DIR` is `${HOME}/.localai/tools`. The harness must
ensure this directory and its `bin/` subdirectory exist before the first
isolated install. The harness must also expose `LOCALAI_TOOL_DIR` as an
environment variable to every shell-class skill at execution time, so
skills that reference it in `sandbox.writable_paths` or `dispatch.command`
can resolve it.

### Task 3c: Sandbox enforcement

For every `dispatch.kind` in `{shell, python, agent}`, the harness must
wrap the subprocess in an OS-level sandbox derived from
`metadata.localai.sandbox`:

1. **Variable substitution**: expand `${HOME}`, `${SKILL_NAME}`,
   `${LOCALAI_TOOL_DIR}`, `${LOCALAI_OUTPUT_DIR}`, and any other env vars
   referenced in `writable_paths` / `readable_paths`. Reject any path that
   doesn't resolve to an absolute path the user can access.
2. **PATH composition**: build the sandbox subprocess's `PATH` env var
   explicitly. Default: `${LOCALAI_TOOL_DIR}/bin:/usr/bin:/bin`. Do NOT
   inherit the harness's PATH wholesale — `~/.local/bin` and other
   user-controlled paths are excluded by default. For each non-isolated
   install kind a skill declared, add the appropriate system path
   (`/opt/homebrew/bin` for brew on Apple Silicon, `/usr/local/bin` for
   brew on Intel/Linuxbrew, etc.). Bind-mount `${LOCALAI_TOOL_DIR}/bin`
   into the sandbox as read-only.
3. **Optional: per-skill PATH isolation**. Build a `/tmp/localai-${SKILL_NAME}/bin/`
   symlink farm containing only the binaries in `requires.bins`, and use
   that as the sole PATH entry instead of the full tool dir. Recommended
   for skills processing untrusted input.
4. **Platform dispatch**:
   - macOS: generate a Seatbelt profile (`.sb` syntax) declaring file-write,
     file-read, and network-outbound rules, then invoke `sandbox-exec -f`.
   - Linux: invoke `bwrap` with `--bind`, `--ro-bind`, `--tmpfs /tmp`, and
     `--unshare-net` plus a hostname proxy if `network.allow` is non-empty.
   - Windows: log a warning and run unsandboxed (acceptable for v1).
5. **Network allowlist**: implement via DNS interception (resolver returns
   `NXDOMAIN` for non-allowed hosts) or an HTTP(S) proxy that inspects the
   `Host` header / SNI. The latter is what Claude Code does; it's stronger
   but more work. Start with DNS interception; document the limitation.
6. **Timeout**: enforce `timeout_s` via `subprocess` timeout or
   `os.setpgid` + `SIGKILL` to the process group.
7. **Refuse to execute** any `kind: shell|python|agent` skill that has no
   `sandbox` block. No silent unsandboxed execution. The failure message
   should point the user to this spec section.

Consider integrating `@anthropic-ai/sandbox-runtime` (npm package, MIT) as
the implementation backend rather than reinventing the OS-primitive layer.

### Task 3d: Routing by `dispatch.kind`

The dispatcher branches on `dispatch.kind`:
- `llm` → existing fast path. No subprocess, no sandbox, no dep check.
- `shell` → resolve `dispatch.command` (template with `{input}`
  substitutions), wrap in sandbox per Task 3c, exec, capture stdout/stderr,
  route to `dispatch.output`.
- `python` → resolve `dispatch.script` (relative path under `scripts/`),
  wrap in sandbox, exec via `python <script> <args>`.
- `agent` → invoke the Claude Agent SDK (or equivalent) with the SKILL.md
  body as system prompt, `allowed_tools` derived from `permissions`, `cwd`
  set to a sandbox-controlled working dir, `sandbox` option enabled.

### Task 4: Validator integration

Add a CI step that runs `skills-ref` against the skills directory:

```bash
uv tool install git+https://github.com/agentskills/agentskills
skills-ref validate skills/
```

This catches name/description constraint violations before they break
downstream runtimes.

### Task 5: Cross-runtime symlinks (optional)

Provide a make target that symlinks `.localai/skills` ↔ `.claude/skills` so
the same skill files load under both runtimes:

```bash
ln -s "$PWD/.localai/skills" "$HOME/.claude/skills/localai"
```

This is the cheapest possible interop test: if a skill works in localai and
fails in Claude Code, the divergence is in the harness, not the file.

---

## 7. Worked examples

### 7.1 LLM-only: `explain_error` → `explain-error`

**Before** (current localai format, monolithic file at `skills/explain_error.md`):

```yaml
---
name: explain_error
description: Wyjaśnia błąd / stack trace / log ze schowka — diagnoza w 2-3 zdaniach + sugerowana naprawa.
triggers:
  - "wytłumacz błąd"
  - "wyjaśnij błąd"
  - "co to za błąd"
  - "explain error"
  - "what is this error"
capture:
  silence_s: 1.5
  max_s: 8.0
dispatch:
  kind: llm
  inputs: [clipboard]
  output: notification
permissions:
  - llm.complete
  - clipboard.read
  - notify
---
Diagnozujesz błąd / stack trace / log linijki ze schowka.
...
```

**After** (spec-compliant, at `skills/explain-error/SKILL.md`):

```yaml
---
name: explain-error
description: Diagnoses an error, stack trace, or log line from the clipboard and returns a 2-3 sentence diagnosis plus suggested fix. Use when the user says "wytłumacz błąd", "wyjaśnij błąd", "co to za błąd", "explain error", or "what is this error", or has just copied a stack trace to the clipboard.
license: MIT
metadata:
  localai:
    triggers:
      - "wytłumacz błąd"
      - "wyjaśnij błąd"
      - "co to za błąd"
      - "explain error"
      - "what is this error"
    capture:
      silence_s: 1.5
      max_s: 8.0
    dispatch:
      kind: llm
      inputs: [clipboard]
      output: notification
    permissions:
      - llm.complete
      - clipboard.read
      - notify
---

Diagnozujesz błąd / stack trace / log linijki ze schowka.

ZAWARTOŚĆ SCHOWKA:
{clipboard}

Format odpowiedzi (po polsku, max 3-4 zdania):
1. **Diagnoza** — jedno zdanie: co konkretnie się zepsuło i dlaczego.
2. **Sugerowana naprawa** — jedno-dwa zdania: co zrobić żeby to poszło.
3. **(opcjonalnie)** Jedna linijka „Uwaga:" jeśli to symptom czegoś większego (race condition, memory leak, security issue) i warto to oznaczyć.

Reguły:
- Bez gadania na okrągło. Konkret, nie tutorial.
- Jeśli SCHOWEK nie wygląda jak błąd/log/exception — odpowiedz „To nie wygląda na błąd. Skopiuj stack trace albo komunikat błędu i powtórz."
- Zwróć **wyłącznie** odpowiedź według formatu, bez wstępu.
```

What changed:
- Directory `skills/explain-error/` with `SKILL.md` inside (not a flat `.md`).
- `name`: underscore → hyphen.
- `description`: rewritten to encode both what and when in one field. Keeps
  Polish keywords for LLM routing.
- localai-specific fields moved under `metadata.localai`.
- Added `license`.
- Body unchanged.
- No `requires`, `install`, or `sandbox` blocks — `kind: llm` doesn't run
  subprocesses.

### 7.2 Shell with deps + sandbox: `youtube-subs`

A new skill that exercises `dispatch.kind: shell`, dependency declarations,
and sandbox config. Demonstrates the full shell-class skill shape.

Directory layout:

```
skills/youtube-subs/
└── SKILL.md
```

`skills/youtube-subs/SKILL.md`:

```yaml
---
name: youtube-subs
description: Downloads English auto-generated subtitles for a YouTube video as SRT and saves them to the user's configured output directory. Use when the user says "ściągnij napisy", "pobierz napisy", "youtube subs", "download subtitles", or pastes a YouTube URL and asks for subtitles or a transcript.
license: MIT
compatibility: Requires yt-dlp and network access to youtube.com.
metadata:
  localai:
    triggers:
      - "ściągnij napisy"
      - "pobierz napisy"
      - "youtube subs"
      - "download subtitles"
      - "youtube subtitles"
    capture:
      silence_s: 1.5
      max_s: 8.0
    dispatch:
      kind: shell
      inputs: [url]
      command: |
        yt-dlp \
          --retries 10 --retry-sleep 5 \
          --sleep-subtitles 3 \
          --skip-download --write-auto-subs --sub-langs "en.*" \
          --convert-subs srt \
          -o "${LOCALAI_OUTPUT_DIR}/%(title)s.%(ext)s" \
          "{url}"
      output: notification
    permissions:
      - shell.exec
      - fs.write
      - net.http
      - notify
    requires:
      bins: [yt-dlp]
      env: [LOCALAI_OUTPUT_DIR]
    install:
      - kind: uv
        package: yt-dlp
        bins: [yt-dlp]
        # isolated: true (default for uv) — installs to ${LOCALAI_TOOL_DIR}/yt-dlp/
        # so it doesn't collide with a user's project-level yt-dlp.
      - kind: pipx
        package: yt-dlp
        bins: [yt-dlp]
        # fallback if uv isn't available; same isolation guarantee.
      - kind: brew
        formula: yt-dlp
        bins: [yt-dlp]
        isolated: false
        # last resort on macOS without uv/pipx; pollutes /opt/homebrew.
    sandbox:
      writable_paths:
        - "${LOCALAI_OUTPUT_DIR}"
        - "/tmp/localai-youtube-subs"
      network:
        allow:
          - youtube.com
          - "*.youtube.com"
          - googlevideo.com
          - "*.googlevideo.com"
          - i.ytimg.com
      timeout_s: 300
---

# YouTube subtitles downloader

Fetches the English auto-generated subtitles for a single YouTube video and
saves them as an SRT file in the configured output directory.

## Input

A single YouTube URL, captured from clipboard or voice transcript.

## Output

An `.srt` file in `${LOCALAI_OUTPUT_DIR}`, named after the video title.
A notification is sent on success or failure.

## Behaviour notes

- Only auto-generated English subtitles are fetched (`--sub-langs "en.*"`).
  Other languages require a separate skill or a parameter extension.
- The video itself is not downloaded (`--skip-download`).
- Retries are aggressive (10 attempts with 5s backoff) because YouTube
  rate-limits subtitle endpoints.
- If yt-dlp returns "no subtitles available", the notification says so —
  the harness should not retry or escalate.

## Manual invocation reference

For testing outside the harness:

```bash
yt-dlp \
  --retries 10 --retry-sleep 5 --sleep-subtitles 3 \
  --skip-download --write-auto-subs --sub-langs "en.*" --convert-subs srt \
  -o "$HOME/Videos/%(title)s.%(ext)s" \
  "https://www.youtube.com/watch?v=jPFnExc2c7Q"
```
```

What this skill demonstrates:

- **`compatibility`** carries the human-readable dep summary (spec-standard
  field, ≤ 500 chars). Other runtimes that read it get useful info.
- **`requires`** carries the machine-readable dep manifest. Resolved by the
  harness at load time.
- **`install`** offers three resolution paths; harness picks first supported.
- **`dispatch.command`** is a template with `{url}` substitution from
  `dispatch.inputs`. Env vars (`${LOCALAI_OUTPUT_DIR}`) are also substituted.
- **`sandbox.network.allow`** is tight: only YouTube and its CDN. yt-dlp
  has `--exec` for arbitrary post-download shell, but with no network beyond
  the allowlist and writes confined to two paths, the blast radius is bounded.
- **`sandbox.writable_paths`** includes both the real output dir and a
  per-skill scratch dir under `/tmp` for yt-dlp's temporary files.
- **Body** is documentation for humans and for a future `kind: agent` fork.
  None of it is executed — `kind: shell` is fully deterministic.

What this skill deliberately doesn't do:

- It does NOT use `dispatch.kind: agent`. The operation is a single fixed
  command with one variable; an agent loop would be overhead. Reserve
  `agent` for skills where the LLM genuinely needs to decide what to run.
- It does NOT add a `dispatch.publish_to` staging step. The user's
  `LOCALAI_OUTPUT_DIR` is the intended target; direct write is fine. Use
  staging for shared or sensitive targets, not personal media dirs.
- It does NOT install yt-dlp silently on first invocation. If the harness
  detects yt-dlp missing at skill load, it prompts the user once and
  marks the skill inactive on rejection.

---

## 8. Validation checklist

Before considering a SKILL.md complete:

**Spec-level (all skills):**

- [ ] File is named exactly `SKILL.md`.
- [ ] Frontmatter starts on line 1 with `---` and closes with another `---`.
- [ ] `name` matches `^[a-z0-9]+(-[a-z0-9]+)*$` and equals the parent directory name.
- [ ] `description` is 1–1024 characters and includes when-to-use signal.
- [ ] No `<` or `>` in any frontmatter value.
- [ ] If `allowed-tools` present, it's a space-delimited string (not a list).
- [ ] localai-specific fields are under `metadata.localai`, not at the top level.
- [ ] Body is under 500 lines / 5000 tokens; longer material moved to `references/`.
- [ ] All in-body file references use relative paths from skill root.
- [ ] `skills-ref validate` passes (or the equivalent localai validator).

**Shell-class skills (`dispatch.kind` in `{shell, python, agent}`):**

- [ ] `metadata.localai.sandbox` block is present. No silent unsandboxed
      execution.
- [ ] `sandbox.writable_paths` is the minimum needed — no `${HOME}` alone,
      no `/`, no `/tmp` without skill-scoped subdir.
- [ ] `sandbox.network.allow` is the minimum needed — no `["*"]` without
      an explicit comment in the body explaining why.
- [ ] `sandbox.timeout_s` is set (or default 60s is acceptable for this skill).
- [ ] `requires.bins` lists every binary the command/script invokes,
      including transitive deps (e.g. `ffmpeg` if yt-dlp uses it for conversion).
- [ ] `requires.env` lists every env var referenced in `dispatch.command`
      or `sandbox` paths.
- [ ] `install` has at least one step whose `kind` is supported on the
      target OS. Cross-platform skills should list multiple kinds.
- [ ] Prefer `uv` or `pipx` (isolated by default) over `pip` (not isolatable).
- [ ] No `isolated: true` on `brew`, `apt`, `npm`, or `system` kinds — these
      can't honour it and the harness will reject the skill.
- [ ] No `isolated: true` on `pip` — bare pip doesn't support per-tool
      isolation; use `uv` or `pipx` instead.
- [ ] If any install step has `isolated: false`, the body or `compatibility`
      field explains why (e.g. "ffmpeg has no isolatable distribution").
- [ ] `compatibility` field summarises the dep situation in human language
      (≤ 500 chars). Helps other runtimes and human readers.
- [ ] No use of yt-dlp `--exec`, `--exec-before-download`, or equivalent
      arbitrary-shell escape hatches in tool flags. If a flag like this is
      genuinely needed, add a comment explaining why and tighten the
      sandbox further.

---

## 9. Compatibility matrix (what survives across runtimes)

| Field                        | localai | Claude Code | Codex | Cursor | OpenClaw | Copilot |
|------------------------------|---------|-------------|-------|--------|----------|---------|
| `name`                       | ✓       | ✓           | ✓     | ✓      | ✓        | ✓       |
| `description`                | ✓       | ✓           | ✓     | ✓      | ✓        | ✓       |
| `license`                    | ✓       | ✓           | ✓     | ✓      | ✓        | ✓       |
| `compatibility`              | ✓       | ✓           | ✓     | ✓      | ✓        | ✓       |
| `metadata.*` (vendor ns)     | ✓       | ignored*    | ignored* | ignored* | partial | ignored* |
| `allowed-tools`              | ignored | ✓           | ignored | ignored | ✓        | ignored |
| `metadata.localai.*`         | ✓       | ignored     | ignored | ignored | ignored  | ignored |

*"ignored" here means the field is preserved by the parser but not acted on.

**Rule of thumb:** a skill that uses only `name`, `description`, and a Markdown
body works everywhere. Everything else is a runtime-specific enhancement.

---

## 10. References for further reading

- Full spec: <https://agentskills.io/specification.md>
- llms.txt index: <https://agentskills.io/llms.txt>
- Anthropic reference implementations (production-grade skills for pdf, docx,
  pptx, xlsx, skill-creator): <https://github.com/anthropics/skills>
- Claude Agent SDK Skills integration: <https://platform.claude.com/docs/en/agent-sdk/skills>
- skill-creator (meta-skill that teaches the format): in
  `https://github.com/anthropics/skills/tree/main/skills/skill-creator`
- Claude Code sandbox documentation (Seatbelt/bubblewrap primitives):
  <https://code.claude.com/docs/en/sandboxing>
- `@anthropic-ai/sandbox-runtime` (MIT-licensed reusable sandbox runtime):
  <https://www.npmjs.com/package/@anthropic-ai/sandbox-runtime>
- OpenClaw `metadata.openclaw` extension (reference for the `requires` +
  `install` schema localai adopts): <https://github.com/openclaw/clawhub/blob/main/docs/skill-format.md>

---

## 11. Notes for the coding agent

- Don't rewrite skill body content during migration unless asked. The
  description field rewrite is the only content change required by the spec.
- Preserve all comments and ordering in YAML where the parser allows
  (ruamel.yaml round-trip mode is good for this).
- When in doubt about a field's semantics, fetch the live spec from
  agentskills.io — the spec evolves and this brief may lag.
- If the harness already parses `triggers`/`capture`/`dispatch`/`permissions`
  from the top level, add a temporary shim that reads from both locations
  during the migration period, then remove the shim once all skills are
  converted.
- The dependency resolution (Task 3b) and sandbox enforcement (Task 3c)
  layers should land in the harness **before** the first shell-class skill
  is committed to the repo. Don't ship a `kind: shell` skill against a
  harness that can't sandbox it — the failure mode is "skill runs anyway
  with no isolation," which is worse than "skill refuses to load."
- The `requires.bins` PATH check at skill load time should be cached.
  Re-running `shutil.which` for every skill on every harness startup gets
  expensive once you have 20+ skills.
- Variable substitution in `dispatch.command` and `sandbox.*` paths must
  happen in the harness, not via `shell=True`. Shelling out to interpolate
  variables defeats the sandbox before the command even starts. Use Python
  string substitution with explicit allowlists of permitted variables.
- For Windows support: don't try to emulate Seatbelt or bubblewrap. Either
  require WSL2 (and use the Linux path) or run unsandboxed with a loud
  warning. Native Windows sandboxing is a separate project.
