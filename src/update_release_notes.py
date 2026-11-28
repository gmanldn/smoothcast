"""Offline release notes for the Updates group (#582): recent user-facing changelog entries.

Pure and bounded: reads at most ``MAX_BYTES`` of the local CHANGELOG.md, never the network.
Automatic version/changelog bookkeeping and test/CI-only entries are left out.
"""
from __future__ import annotations

import re
from pathlib import Path

MAX_BYTES = 256 * 1024
_ENTRY = re.compile(r"^- (\S+) \*\*(\d\d:\d\d:\d\d) · ([^*]+)\*\* — (.+)$")
_HIDDEN = ("Maintenance", "Tests/CI", "Documentation")
_LINK = re.compile(r"\s*·\s*\[`[0-9a-f]+`\]\([^)]*\)\s*$")
_REF = re.compile(r"\s*\((?:Refs|Fixes|Closes) #\d+\)")
_PROVISIONAL = "<!--"


def parse(text: str, limit: int = 8) -> list[str]:
    """Newest-first plain-language lines, at most ``limit``."""
    notes: list[str] = []
    for line in text.splitlines():
        m = _ENTRY.match(line.strip())
        if not m or any(h in m.group(3) for h in _HIDDEN):
            continue
        body = m.group(4)
        body = body.split(_PROVISIONAL, 1)[0]
        body = _REF.sub("", _LINK.sub("", body)).replace("\\[", "[").replace("\\]", "]").strip()
        if body and body not in notes:
            notes.append(body[:200])
        if len(notes) >= limit:
            break
    return notes


def load(root, limit: int = 8) -> list[str]:
    """Notes from ``root/CHANGELOG.md``; empty when missing or unreadable."""
    try:
        with (Path(root) / "CHANGELOG.md").open("rb") as fh:
            return parse(fh.read(MAX_BYTES).decode("utf-8", errors="replace"), limit)
    except OSError:
        return []
