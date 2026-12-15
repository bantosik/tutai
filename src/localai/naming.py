"""Filenames from generated text — shared by vault notes and outbox files."""

from __future__ import annotations

import re

_SLUG_STRIP = re.compile(r"[^a-z0-9]+")
_TITLE = re.compile(r"^#\s+(.+)$|^title:\s*[\"']?(.+?)[\"']?\s*$", re.MULTILINE)


def slugify(text: str, limit: int = 60) -> str:
    """A filename fragment from a generated note's own title.

    Polish diacritics fold to ASCII so the filename is typeable and
    matches the vault's existing names; anything else becomes a hyphen.
    """
    folded = text.lower()
    for a, b in zip("ąćęłńóśźż", "acelnoszz"):
        folded = folded.replace(a, b)
    slug = _SLUG_STRIP.sub("-", folded).strip("-")
    return slug[:limit].rstrip("-") or "note"


def title_of(content: str) -> str:
    """The note's own title — its first `# ` heading, or a frontmatter
    `title:`. Empty when it has neither, which the caller must handle
    rather than writing a file called `note.md` and hoping."""
    for match in _TITLE.finditer(content):
        found = match.group(1) or match.group(2)
        if found and found.strip():
            return found.strip()
    return ""
