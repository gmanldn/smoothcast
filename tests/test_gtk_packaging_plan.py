"""Ratchet (#2007): docs/GTK_PACKAGING_PLAN.md names only files and keys that exist.

The plan lists, per packaging file, the exact strings or JSON keys that change when GTK is
deleted. It is useless once an anchor has been edited away (the plan is stale) or a packaging
file that still mentions GTK is missing from it (the plan is incomplete). Anchors are literal
strings, not line numbers, so unrelated merges cannot break this. Nothing here builds a
package: native Windows/macOS/Flatpak behaviour stays UNVERIFIED.
"""
from __future__ import annotations

import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "docs" / "GTK_PACKAGING_PLAN.md"
GTK_WORDS = re.compile(r"gtk|msys2|pygobject|libadwaita|gi\.repository", re.IGNORECASE)
# Packaging surface: what a build, an installer or an update carries.
SCOPE_GLOBS = ("packaging/**/*", "setup/*", "scripts/build_*.py", ".github/workflows/package*.yml",
               ".github/workflows/flatpak.yml")
SCOPE_FILES = ("pyproject.toml", "sc.py", "SmoothCast.bat", "scripts/ci/fix_macos_pillow_harfbuzz.py",
               "scripts/ci/windows_payload.py", "scripts/ci/smoke_windows_msi.py",
               "scripts/ci/verify_installed_artifact.py", "scripts/ci/verify_frozen_artifact.py")
# Generated or lock data: GTK may appear in hashes or names without being a packaging decision.
IGNORED = {"packaging/SmoothCast-NOTICE.txt", "packaging/flatpak/requirements.lock.txt",
           "packaging/flatpak/python3-deps.json.lock"}
REQUIRED = {"packaging/SmoothCast.spec", "packaging/flatpak/io.github.gmanldn.SmoothCast.json",
            "packaging/windows/Product.wxs", "scripts/build_windows_msi.py", "scripts/build_release.py",
            "setup/native_runtime.py", "setup/bootstrap.py", "setup/managed_probe.py",
            ".github/workflows/package.yml", ".github/workflows/flatpak.yml", "src/cli.py",
            "src/frozen_entry.py", "setup/launch.py", "setup/shortcuts.py", "setup/macsetup.sh"}


def _rows() -> list[tuple[str, list[str]]]:
    rows = []
    for line in PLAN.read_text(encoding="utf-8").splitlines():
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        if line.startswith("| `") and len(cells) >= 4:
            path = re.fullmatch(r"`([^`]+)`", cells[0])
            if path:
                rows.append((path.group(1), re.findall(r"`([^`]+)`", cells[1])))
    return rows


def _json_key(data: object, dotted: str) -> object:
    for part in dotted.split("."):
        if not isinstance(data, dict) or part not in data:
            return None
        data = data[part]
    return data


def test_plan_has_rows_for_every_required_packaging_file():
    named = {path for path, _ in _rows()}
    assert REQUIRED <= named, f"missing from docs/GTK_PACKAGING_PLAN.md: {sorted(REQUIRED - named)}"


def test_every_row_names_an_existing_file_and_anchors_that_still_exist():
    problems = []
    for path, anchors in _rows():
        target = ROOT / path
        if not target.is_file():
            problems.append(f"{path}: no such file")
            continue
        if not anchors:
            problems.append(f"{path}: row has no anchor")
            continue
        text = target.read_text(encoding="utf-8", errors="replace")
        for anchor in anchors:
            if anchor.startswith("json:"):
                key, _, expected = anchor[5:].partition("=")
                value = _json_key(json.loads(text), key)
                if value is None or (expected and str(value) != expected):
                    problems.append(f"{path}: JSON key {anchor[5:]} not found")
            elif anchor not in text:
                problems.append(f"{path}: anchor {anchor!r} not found")
    assert not problems, "stale docs/GTK_PACKAGING_PLAN.md:\n" + "\n".join(problems)


def test_every_packaging_file_that_mentions_gtk_is_in_the_plan():
    named = {path for path, _ in _rows()}
    candidates = {p.relative_to(ROOT).as_posix() for pattern in SCOPE_GLOBS for p in ROOT.glob(pattern)
                  if p.is_file()} | {f for f in SCOPE_FILES if (ROOT / f).is_file()}
    unnamed = sorted(
        path for path in candidates - IGNORED - named
        if GTK_WORDS.search((ROOT / path).read_text(encoding="utf-8", errors="ignore")))
    assert not unnamed, f"packaging files mentioning GTK but absent from docs/GTK_PACKAGING_PLAN.md: {unnamed}"
