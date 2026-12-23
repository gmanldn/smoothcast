"""Coordinator-owned guard for changes to the visual acceptance oracle (#7553)."""
from __future__ import annotations

import hashlib
import re

APPROVAL_ENV = "SC_VISUAL_APPROVAL_DIGESTS"
PROTECTED = (
    "tests/visual_contract.json",
    "tests/visual_baselines/",
    "src/visual_diff.py",
    "scripts/visual_diff.py",
    "scripts/visual_gallery.py",
    "scripts/visual_audio_reference.py",
    "scripts/visual_baseline_integrity.py",
    "scripts/ci/visual_approval.py",
)


def protected_delta(git, base: str, candidate: str) -> str:
    """Compare exact blob IDs/modes, including deletions, not mutable PR metadata."""
    return git("diff", "--raw", "--no-abbrev", "--no-renames", "--no-ext-diff",
               base, candidate, "--", *PROTECTED)


def digest(delta: str) -> str:
    return hashlib.sha256(delta.encode("utf-8")).hexdigest()


def refusal(delta: str, approved: str = "") -> str | None:
    if not delta:
        return None
    token = digest(delta)
    allowed = approved.split()  # exact, whitespace-separated digests; no wildcard
    if any(not re.fullmatch(r"[0-9a-f]{64}", value) for value in allowed):
        return "invalid coordinator visual approval configuration"
    if token in allowed:
        return None
    return f"visual acceptance oracle changed; owner approval required: {token}"
