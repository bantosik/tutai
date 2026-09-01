"""The web consoles are JavaScript embedded in Python strings, and nothing
checked that the JavaScript parses.

That is not hypothetical: a `join(" \\n")` written into a non-raw Python
string became a literal newline inside a JS string literal, which is a
syntax error, which meant the entire script block failed to parse and the
page rendered as an empty toolbar. Python was happy, ruff was happy,
pyright was happy, every test passed, and the page was blank.

`node --check` is the cheapest oracle that actually discriminates here.
Skipped when node is absent so the suite still runs on a machine without
it; CI has node because the Stream Deck client needs it.
"""

from __future__ import annotations

import shutil
import subprocess

import pytest

from pathlib import Path

from localai.inbox_ui import INBOX_HTML
from localai.registers_ui import REGISTERS_HTML

PAGES = {"inbox_ui": INBOX_HTML, "registers_ui": REGISTERS_HTML}

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node not installed"
)


def _scripts(html: str) -> list[str]:
    out = []
    rest = html
    while "<script>" in rest:
        _, rest = rest.split("<script>", 1)
        body, rest = rest.split("</script>", 1)
        out.append(body)
    return out


@pytest.mark.parametrize("name", sorted(PAGES))
def test_embedded_javascript_parses(name: str, tmp_path) -> None:
    blocks = _scripts(PAGES[name])
    assert blocks, f"{name}: expected at least one <script> block"
    for n, body in enumerate(blocks):
        path = tmp_path / f"{name}_{n}.js"
        path.write_text(body, encoding="utf-8")
        cp = subprocess.run(
            ["node", "--check", str(path)],
            capture_output=True, text=True, timeout=30.0, check=False,
        )
        assert cp.returncode == 0, f"{name} block {n} does not parse:\n{cp.stderr}"


# ── the Python side of the same problem ──────────────────────────────────

SOURCES = [Path(__file__).parent.parent / "src" / "localai" / f
           for f in ("inbox_ui.py", "registers_ui.py")]


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.name)
def test_no_invalid_escape_sequences(path) -> None:
    """A regex written into a non-raw Python string is a trap in both
    directions.

    `\\d` is not a Python escape, so Python warns and leaves it — the JS
    ends up correct, which is why it survives review. `\\s` inside a JS
    string literal is worse: it becomes a real newline and the whole
    script block stops parsing.

    `make check` cannot catch either on its own, because a cached .pyc
    suppresses SyntaxWarning on every import after the first — so this
    compiles from source, where the warning always fires.
    """
    import warnings

    source = path.read_text(encoding="utf-8")
    with warnings.catch_warnings():
        warnings.simplefilter("error", SyntaxWarning)
        compile(source, str(path), "exec")
