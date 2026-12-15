"""`localai-doctor` — environment and deployment health check.

Run it before starting work, after `scripts/install.sh`, and any time the
app behaves oddly. It answers "is this machine actually set up to run
LocalAI right now?" — as opposed to `scripts/ci.sh`, which answers "is the
code correct?".

Why this exists: on 2026-08-14 a `brew upgrade python` left the TCC-scoped
interpreter bundle linked against a Cellar path that no longer existed. Both
LaunchAgents crash-looped for twelve days — 13,950 `dyld: Library not loaded`
respawns in each log — and nothing reported it. Every check here is a symptom
that was, or could have been, invisible.

Design note: each check is a pure function over already-gathered inputs, with
the subprocess/filesystem work done by the collectors at the bottom. That
keeps the logic unit-testable without a real machine in the state being
diagnosed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

OK = "ok"
WARN = "warn"
FAIL = "fail"

_SYMBOL = {OK: "✓", WARN: "!", FAIL: "✗"}

MENUBAR_LABEL = "com.localai.menubar"
SERVER_LABEL = "com.localai.server"

# Agent logs, and the size past which they are worth truncating. The pair of
# logs that recorded the crash loop reached 8.8 MB each.
LOG_PATHS = [
    Path("/tmp/localai-app.log"),
    Path("/tmp/localai-server.err.log"),
    Path("/tmp/localai-server.out.log"),
    Path("/tmp/localai-dispatch.log"),
]
LOG_SIZE_WARN_MB = 25

# oMLX is a separate service (Homebrew-managed, not owned by this repo) that
# serves the LLM behind `llm_backend: remote`. We verify it; we never
# provision it, and we never read its credentials — see check_omlx_server.
OMLX_URL = "http://127.0.0.1:5555"
OMLX_SETTINGS = Path("~/.omlx/settings.json").expanduser()
OMLX_MODELS_HINT = "~/.omlx/models"

# Strings an agent only prints once it has started successfully. Used to date
# a loader failure as historical rather than current — see check_no_crash_loop.
STARTUP_MARKERS = (
    "[skills] loaded",        # menu-bar app, after skill registry load
    "[icon] state=",          # menu-bar app, first icon paint
    "Application startup complete",   # uvicorn
    "[timing] http",          # server, first request served
)


@dataclass(frozen=True)
class Result:
    name: str
    status: str
    detail: str
    fix: str = ""

    def render(self) -> str:
        line = f"{_SYMBOL[self.status]} {self.name}: {self.detail}"
        if self.fix and self.status != OK:
            line += f"\n    → {self.fix}"
        return line


# ── pure checks ──────────────────────────────────────────────────────────

def check_bundle_linkage(
    otool_output: str, exists: Callable[[str], bool] = os.path.exists
) -> Result:
    """Every Homebrew library the bundle links must still be on disk.

    This is the direct symptom of the crash-loop incident: the executable
    referenced .../python@3.13/3.13.2/... after Homebrew had moved to 3.13.15
    and deleted the old Cellar directory.
    """
    libs = re.findall(r"/opt/homebrew/\S+", otool_output)
    if not libs:
        return Result(
            "bundle linkage",
            WARN,
            "no Homebrew libraries linked — unexpected for a framework build",
        )
    missing = [lib for lib in libs if not exists(lib)]
    if missing:
        return Result(
            "bundle linkage",
            FAIL,
            f"{len(missing)} of {len(libs)} linked libraries missing: {missing[0]}",
            "scripts/install.sh  (rebuilds the bundle against the current interpreter)",
        )
    return Result("bundle linkage", OK, f"all {len(libs)} Homebrew libraries resolve")


def check_bundle_tracks_homebrew(otool_output: str, opt_target: str | None) -> Result:
    """The bundle should link the version Homebrew currently points `opt` at.

    This is the early-warning form of the check above. Homebrew keeps the old
    Cellar directory around until a cleanup, so there is a window where the
    linkage still resolves but is already stale. Catching it here means
    rebuilding before it becomes a crash loop rather than after.
    """
    linked = re.search(r"/opt/homebrew/Cellar/([^/]+)/([^/]+)/", otool_output)
    if not linked:
        return Result("bundle freshness", WARN, "no Cellar path in linkage; cannot compare")
    formula, linked_version = linked.group(1), linked.group(2)
    if opt_target is None:
        return Result(
            "bundle freshness", WARN, f"cannot resolve /opt/homebrew/opt/{formula}"
        )
    current = Path(opt_target).name
    if current != linked_version:
        return Result(
            "bundle freshness",
            FAIL,
            f"bundle links {formula} {linked_version}, Homebrew now has {current}",
            "scripts/install.sh  (rebuild now — the old Cellar dir will be removed "
            "by the next `brew cleanup`, and both agents will crash-loop when it is)",
        )
    return Result("bundle freshness", OK, f"tracks current {formula} {linked_version}")


def check_bundle_identity(codesign_dv_output: str) -> Result:
    """The bundle must keep its own code-signing identity.

    TCC grants (Microphone, Accessibility) are keyed to this identifier; if it
    reverts to the stock Python identity the grants silently apply to the
    global interpreter instead, and the wake word stops working.

    Deliberately uses `codesign -dv` (display) rather than `codesign -v`
    (verify). `codesign -v` FAILS on this healthy bundle with "code has no
    resources but signature indicates they must be present", because
    make-scoped-python.sh signs the bare binary outside the bundle and moves
    it in — on purpose, so codesign does not try to seal the whole bundle,
    which means there is no Contents/_CodeSignature. Verifying here would
    report a permanent false failure. Do not "fix" this to `codesign -v`.
    """
    m = re.search(r"^Identifier=(.+)$", codesign_dv_output, re.MULTILINE)
    if not m:
        return Result(
            "bundle identity",
            FAIL,
            "no code signature found",
            "scripts/install.sh  (re-signs the bundle as com.localai.agent)",
        )
    identifier = m.group(1).strip()
    if identifier != "com.localai.agent":
        return Result(
            "bundle identity",
            FAIL,
            f"signed as {identifier!r}, expected 'com.localai.agent'",
            "scripts/install.sh, then re-grant Microphone + Accessibility in "
            "System Settings → Privacy & Security",
        )
    return Result("bundle identity", OK, "com.localai.agent")


def check_agent(label: str, launchctl_output: str | None) -> Result:
    """A LaunchAgent must be loaded and running."""
    short = label.rsplit(".", 1)[-1]
    if launchctl_output is None:
        return Result(
            f"agent {short}",
            FAIL,
            "not loaded",
            f"scripts/install.sh  (or: launchctl bootstrap gui/$(id -u) "
            f"~/Library/LaunchAgents/{label}.plist)",
        )
    state = re.search(r"^\s*state\s*=\s*(\S+)", launchctl_output, re.MULTILINE)
    pid = re.search(r"^\s*pid\s*=\s*(\d+)", launchctl_output, re.MULTILINE)
    if state and state.group(1) == "running" and pid:
        return Result(f"agent {short}", OK, f"running (pid {pid.group(1)})")
    return Result(
        f"agent {short}",
        FAIL,
        f"loaded but not running (state={state.group(1) if state else 'unknown'})",
        f"launchctl kickstart -k gui/$(id -u)/{label}  — then check its log",
    )


def check_no_crash_loop(label: str, log_tail: str) -> Result:
    """The agent's recent log must be free of dynamic-loader failures.

    A `dyld: Library not loaded` means the process is dying at startup and
    launchd is respawning it every ThrottleInterval seconds.

    The subtlety: these logs are never rotated, so a *historical* crash loop
    stays in the tail forever. Naively grepping the tail reports a healthy
    agent as broken — the first version of this check did exactly that. So a
    loader failure only counts if no successful-startup marker appears after
    it. That is the same reasoning a human applies when reading the log, and
    it is why STARTUP_MARKERS must be kept in sync with what the agents
    actually print once they are up.
    """
    short = label.rsplit(".", 1)[-1]
    last_fail = max(log_tail.rfind("Library not loaded"), log_tail.rfind("dyld["))
    if last_fail == -1:
        return Result(f"{short} startup", OK, "no loader failures in recent log")
    last_ok = max(log_tail.rfind(m) for m in STARTUP_MARKERS)
    if last_ok > last_fail:
        return Result(
            f"{short} startup", OK, "started cleanly (older loader failures in log)"
        )
    return Result(
        f"{short} startup",
        FAIL,
        "loader failures with no successful start after them — agent is crash-looping",
        "scripts/install.sh  (rebuilds the bundle), then check the log again",
    )


def check_log_sizes(sizes: dict[Path, int], limit_mb: int = LOG_SIZE_WARN_MB) -> Result:
    """Oversized logs usually mean something is repeating."""
    big = {p: n for p, n in sizes.items() if n > limit_mb * 1024 * 1024}
    if big:
        worst = max(big, key=lambda p: big[p])
        return Result(
            "log sizes",
            WARN,
            f"{len(big)} log(s) over {limit_mb}MB — largest {worst.name} "
            f"at {big[worst] / 1024 / 1024:.0f}MB",
            "localai-logscan  (find what is repeating), then truncate: "
            f": > {worst}",
        )
    return Result("log sizes", OK, f"all under {limit_mb}MB")


def check_outboxes(outboxes: list) -> Result:
    """Labels are unique and every folder is there to be written to."""
    if not outboxes:
        return Result("outboxes", OK, "none configured")
    labels = [o.label for o in outboxes]
    problems = [f"duplicate label {x!r}" for x in sorted({x for x in labels if labels.count(x) > 1})]
    for o in outboxes:
        if not o.resolved_path.is_dir():
            problems.append(f"{o.label}: folder not found: {o.resolved_path}")
        elif not os.access(o.resolved_path, os.W_OK):
            problems.append(f"{o.label}: not writable: {o.resolved_path}")
    if problems:
        return Result("outboxes", FAIL, "; ".join(problems),
                      "create the folder, or fix outboxes: in ~/.config/localai/config.yaml")
    return Result("outboxes", OK, ", ".join(labels))


def check_memory_profile(profile: str, ram_gb: float | None) -> Result:
    """The machine has the memory its config's `profile:` is sized for.

    A warning, never a failure: a profile is a size estimate, and oMLX will
    still run a model that does not fit — it just swaps until it is useless.
    That slow death is what this check names before it happens."""
    from localai.config import PROFILE_MIN_RAM_GB

    if ram_gb is None:
        return Result("memory profile", WARN, "could not read physical memory")
    have = f"{ram_gb:.0f}GB RAM"
    if not profile:
        return Result(
            "memory profile", OK, f"{have}; no profile set (config decides each model)"
        )
    need = PROFILE_MIN_RAM_GB.get(profile)
    if need is not None and ram_gb < need:
        return Result(
            "memory profile",
            WARN,
            f"profile {profile!r} wants {need}GB, this Mac has {have}",
            "set `profile: small` in ~/.config/localai/config.yaml (README > Memory profiles)",
        )
    return Result("memory profile", OK, f"{profile} on {have}")


def _ram_gb() -> float | None:
    out = _run(["sysctl", "-n", "hw.memsize"])
    try:
        return int((out or "").strip()) / 1024**3
    except ValueError:
        return None


def check_auto_models(missing: list[str]) -> Result:
    """Models fetched automatically on first use.

    A cold cache is not a failure — the library downloads on demand — so this
    is a WARN, not a FAIL. It is worth surfacing anyway: those downloads need
    network, and "the wake word never fires on a fresh machine, offline" is
    otherwise a mystery rather than a missing file.
    """
    if not missing:
        return Result("auto-fetched models", OK, "whisper, wake word and VAD all cached")
    return Result(
        "auto-fetched models",
        WARN,
        f"not cached yet: {', '.join(missing)}",
        "harmless if you are online — they download on first use; "
        "run the app once with a network connection to warm them",
    )


def check_omlx_server(status: int | None) -> Result:
    """oMLX must be listening. Deliberately checked WITHOUT credentials.

    An unauthenticated request is enough: oMLX answers 401
    `authentication_error` when it is up and enforcing auth, and the
    connection simply fails when it is not running. A refusal is a perfectly
    good liveness signal, so this check never reads, holds, or transmits the
    API key — the safest way to handle a secret is not to touch it.
    """
    if status is None:
        return Result(
            "oMLX server",
            FAIL,
            f"not listening on {OMLX_URL}",
            "omlx start   (or `omlx diagnose` if it refuses to come up)",
        )
    # 401/403 prove it is up and enforcing auth; 200 means auth is disabled.
    if status in (200, 401, 403):
        detail = "reachable" if status != 200 else "reachable (auth disabled)"
        return Result("oMLX server", OK, f"{detail} at {OMLX_URL}")
    return Result(
        "oMLX server",
        WARN,
        f"unexpected HTTP {status} from {OMLX_URL}",
        "omlx diagnose",
    )


def check_omlx_models(required: dict[str, str], present: set[str]) -> Result:
    """Every model the config names must exist in an oMLX model directory.

    `required` maps purpose -> model id. oMLX discovers models as
    subdirectories containing config.json + *.safetensors (see
    `omlx serve --help`); there is no pull subcommand, so the remediation
    below fetches the weights straight from Hugging Face into that layout.
    """
    if not required:
        return Result("oMLX models", OK, "none configured")
    missing = {purpose: name for purpose, name in required.items() if name not in present}
    if not missing:
        names = ", ".join(sorted(required.values()))
        return Result("oMLX models", OK, names)
    first_purpose, first_name = sorted(missing.items())[0]
    return Result(
        "oMLX models",
        FAIL,
        f"{len(missing)} missing: {first_name} (config: {first_purpose})",
        f"hf download mlx-community/{first_name} --local-dir "
        f"{OMLX_MODELS_HINT}/{first_name}"
        "   — oMLX has no pull subcommand; it discovers any subdirectory of "
        "its model dir that holds config.json + *.safetensors",
    )


# ── collectors + runner ──────────────────────────────────────────────────

def _run(cmd: list[str]) -> str | None:
    """Command stdout+stderr, or None if it failed or is unavailable."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=10.0)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    return p.stdout + p.stderr


def _bundle_exe() -> Path:
    return Path(__file__).resolve().parents[2] / ".venv/LocalAI.app/Contents/MacOS/LocalAI"


def _tail(path: Path, lines: int = 200) -> str:
    if not path.exists():
        return ""
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            back = min(f.tell(), lines * 400)
            f.seek(-back, os.SEEK_END)
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _missing_auto_models(config) -> list[str]:
    """Which auto-fetched models are not on disk yet.

    Three different homes, none of them ours: the Hugging Face cache
    (whisper), the installed openWakeWord package (wake word), and the
    LocalAI models dir (Silero VAD).
    """
    missing: list[str] = []

    whisper = (config.models.whisper_model or "").strip()
    if whisper:
        if "/" in whisper:
            cache = Path("~/.cache/huggingface/hub").expanduser() / (
                "models--" + whisper.replace("/", "--")
            )
            if not cache.is_dir():
                missing.append(f"whisper ({whisper})")
        # A bare name (faster-whisper shorthand like "large-v3") resolves
        # inside faster-whisper's own cache layout; not worth guessing at.

    word = (config.wake.word or "").strip()
    if word:
        try:
            import openwakeword

            oww_dir = Path(openwakeword.__file__).parent / "resources" / "models"
            if not any(oww_dir.glob(f"{word}*.onnx")):
                missing.append(f"wake word ({word})")
        except Exception:
            missing.append(f"wake word ({word})")

    vad = Path("~/.local/share/localai/models/silero_vad.onnx").expanduser()
    if not vad.is_file():
        missing.append("silero VAD")

    return missing


def _omlx_model_dirs() -> list[Path]:
    """Model directories from oMLX's settings.json.

    Reads exactly one key — `model.model_dirs` — and returns nothing else.
    That file also holds `auth.api_key` and `auth.secret_key`; this function
    must never surface them, so it selects the field it needs rather than
    handing the parsed document back for a caller to filter. (An ad-hoc
    inspection that dumped the whole file did print the key to a terminal
    once; narrowing at the read site is what stops that recurring.)
    """
    try:
        raw = json.loads(OMLX_SETTINGS.read_text())
    except (OSError, ValueError):
        return [Path(OMLX_MODELS_HINT).expanduser()]
    model = raw.get("model") or {}
    dirs = model.get("model_dirs") or ([model["model_dir"]] if model.get("model_dir") else [])
    return [Path(d).expanduser() for d in dirs] or [Path(OMLX_MODELS_HINT).expanduser()]


def _omlx_present_models() -> set[str]:
    """Model ids oMLX can serve: subdirectories holding a config.json."""
    found: set[str] = set()
    for base in _omlx_model_dirs():
        if not base.is_dir():
            continue
        for child in base.iterdir():
            if not child.is_dir():
                continue
            if (child / "config.json").is_file():
                found.add(child.name)
                continue
            # Hugging Face style nesting: <org>/<repo>/config.json
            try:
                for grandchild in child.iterdir():
                    if grandchild.is_dir() and (grandchild / "config.json").is_file():
                        found.add(grandchild.name)
            except OSError:
                continue
    return found


def _omlx_status() -> int | None:
    """HTTP status from an UNAUTHENTICATED probe, or None if unreachable.

    No Authorization header is sent and no credential is read — a 401 is
    exactly the signal we want. See check_omlx_server.
    """
    try:
        with urllib.request.urlopen(f"{OMLX_URL}/v1/models", timeout=4) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code          # 401/403 => up and enforcing auth
    except (OSError, ValueError):
        return None            # refused / no route => not running


def run_checks(full: bool = False) -> list[Result]:
    results: list[Result] = []
    exe = _bundle_exe()

    if not exe.exists():
        results.append(
            Result(
                "bundle",
                FAIL,
                f"not built at {exe}",
                "scripts/install.sh",
            )
        )
    else:
        otool = _run(["otool", "-L", str(exe)]) or ""
        results.append(check_bundle_linkage(otool))
        formula = re.search(r"/opt/homebrew/Cellar/([^/]+)/", otool)
        opt_target = None
        if formula:
            opt = Path(f"/opt/homebrew/opt/{formula.group(1)}")
            if opt.exists():
                opt_target = str(opt.resolve())
        results.append(check_bundle_tracks_homebrew(otool, opt_target))
        results.append(check_bundle_identity(_run(["codesign", "-dv", str(exe)]) or ""))

    uid = os.getuid()
    for label, log in ((MENUBAR_LABEL, LOG_PATHS[0]), (SERVER_LABEL, LOG_PATHS[1])):
        results.append(check_agent(label, _run(["launchctl", "print", f"gui/{uid}/{label}"])))
        results.append(check_no_crash_loop(label, _tail(log)))

    # Server reachability, via the client the product itself uses.
    from localai import client

    url = os.environ.get("LOCALAI_SERVER", "http://127.0.0.1:8765")
    try:
        client.health(url)
        results.append(Result("server", OK, f"reachable at {url}"))
    except Exception as e:
        results.append(
            Result(
                "server",
                FAIL,
                f"unreachable at {url} ({type(e).__name__})",
                f"launchctl kickstart -k gui/{uid}/{SERVER_LABEL}",
            )
        )

    # Config + model paths.
    config = None
    try:
        from localai.config import load_config
        from localai.models import validate_model_paths

        config = load_config()
        results.append(Result("config", OK, "parses"))
        missing = validate_model_paths(config)
        if missing:
            results.append(
                Result(
                    "model paths",
                    FAIL,
                    f"{len(missing)} missing: {missing[0]}",
                    "make models",
                )
            )
        else:
            results.append(Result("model paths", OK, "all configured paths exist"))
    except Exception as e:
        results.append(
            Result(
                "config",
                FAIL,
                f"failed to load ({type(e).__name__}: {e})",
                "check ~/.config/localai/config.yaml against config.example.yaml",
            )
        )

    # oMLX only matters when the remote LLM backend is selected. It is a
    # separate service (Homebrew-managed): verified here, never provisioned,
    # and probed without credentials. Kept outside the config try/except so a
    # failure here is not misreported as "config failed to load".
    models_cfg = getattr(config, "models", None)
    if config is not None:
        results.append(check_auto_models(_missing_auto_models(config)))
        results.append(check_outboxes(config.outboxes))
        results.append(check_memory_profile(config.profile, _ram_gb()))
    if models_cfg is not None and models_cfg.llm_backend == "remote":
        results.append(check_omlx_server(_omlx_status()))
        required = {
            key: name
            for key, name in (
                ("llm_remote_model", models_cfg.llm_remote_model),
                ("llm_intent_fast_model", models_cfg.llm_intent_fast_model),
            )
            if name
        }
        results.append(check_omlx_models(required, _omlx_present_models()))

    results.append(
        check_log_sizes({p: p.stat().st_size for p in LOG_PATHS if p.exists()})
    )

    if full:
        # Opens a real 160-frame recording, so it is opt-in: it would make
        # the default pass touch hardware and could steal the mic from the
        # running agent.
        from localai.permissions import check_microphone

        if check_microphone():
            results.append(Result("microphone", OK, "input stream opens"))
        else:
            results.append(
                Result(
                    "microphone",
                    FAIL,
                    "cannot open an input stream",
                    "System Settings → Privacy & Security → Microphone → enable LocalAI",
                )
            )

    return results


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Check that this machine is set up to run LocalAI."
    )
    ap.add_argument(
        "--full",
        action="store_true",
        help="also probe the microphone (opens a real input stream)",
    )
    args = ap.parse_args()

    results = run_checks(full=args.full)
    for r in results:
        print(r.render())

    fails = sum(1 for r in results if r.status == FAIL)
    warns = sum(1 for r in results if r.status == WARN)
    print()
    if fails:
        print(f"✗ {fails} failed, {warns} warning(s), {len(results)} checks")
        sys.exit(1)
    print(f"✓ all {len(results)} checks passed" + (f" ({warns} warning(s))" if warns else ""))


if __name__ == "__main__":
    main()
