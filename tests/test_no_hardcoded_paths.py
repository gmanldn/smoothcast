"""Ratchet for #701: the legacy app directory name lives in paths.py.

The allowlist may only shrink. Move a file onto `paths` and delete its entry.
"""
from __future__ import annotations

from pathlib import Path
import re

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
ALLOWED = {
    "paths.py",
}


def _offenders() -> list[str]:
    # Root launchers and scripts must not re-derive the app directory either.
    sources = (*SRC.glob("*.py"), *REPO.glob("*.py"), *(REPO / "scripts").rglob("*.py"))
    component = re.compile(r"['\"]cast-control['\"]")
    return sorted(p.name for p in sources
                  if component.search(p.read_text(encoding="utf-8", errors="ignore")))


def test_cast_control_literal_only_in_allowlist():
    offenders = [name for name in _offenders() if name not in ALLOWED]
    assert offenders == [], f"use paths.config_dir()/cache_dir(): {offenders}"


def test_allowlist_only_shrinks():
    stale = sorted(name for name in ALLOWED
                   if name != "paths.py" and name not in _offenders())
    assert stale == [], f"remove these; they no longer hardcode the app dir: {stale}"
