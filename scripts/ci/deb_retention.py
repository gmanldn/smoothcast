"""Decide whether the retained qualified Debian package still needs a rebuild (#5166).

Pure and read-only: it checks the retained ``receipt.json`` against the .deb bytes and the
expected source identity, and returns ``("keep", why)`` or ``("rebuild", why)``. It never
deletes, publishes or builds, so the last known good is always preserved.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

MAX_RECEIPT_BYTES = 64 * 1024
MAX_AGE_S = 30 * 86400
_SHA40, _SHA64 = re.compile(r"[0-9a-f]{40}"), re.compile(r"[0-9a-f]{64}")
_VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def reconcile(folder: Path, *, source_sha: str, now: float, max_age: float = MAX_AGE_S) -> tuple[str, str]:
    folder = Path(folder)
    path = folder / "receipt.json"
    try:
        if path.is_symlink() or path.stat().st_size > MAX_RECEIPT_BYTES:
            return "rebuild", "receipt unusable"
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "rebuild", "receipt missing or unreadable"
    if not isinstance(receipt, dict):
        return "rebuild", "receipt malformed"
    version, name = receipt.get("version"), receipt.get("package")
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        return "rebuild", "receipt version invalid"
    if name != f"smoothcast_{version}_amd64.deb":
        return "rebuild", "receipt package name invalid"
    if receipt.get("architecture") != "amd64":
        return "rebuild", "receipt architecture is not amd64"
    if not isinstance(receipt.get("test_receipt"), str) or not _SHA64.fullmatch(receipt["test_receipt"]):
        return "rebuild", "receipt lacks a test receipt"
    if receipt.get("source_sha") != source_sha or not _SHA40.fullmatch(str(source_sha)):
        return "rebuild", "source identity changed"
    promoted = receipt.get("promoted_at")
    if isinstance(promoted, bool) or not isinstance(promoted, (int, float)) or now - promoted > max_age:
        return "rebuild", "receipt expired"
    package = folder / name
    if package.is_symlink() or not package.is_file():
        return "rebuild", "package missing"
    if not isinstance(receipt.get("sha256"), str) or _digest(package) != receipt["sha256"]:
        return "rebuild", "package digest mismatch"
    return "keep", "valid and unchanged"
