"""Classify a push range as a MINOR/MAJOR release or a routine PATCH-class change.

Owner policy (29 Nov 2026): only MAJOR and MINOR version bumps carry the full
cross-platform regression gate; PATCH-class pushes qualify instantly. This reads
``src/version.py`` at the range start and end and prints ``class=minor_major`` or
``class=patch``. Any inability to read both versions fails safe to
``minor_major`` so the gate still runs rather than silently skipping.

It also prints ``major=true`` or ``major=false``: only a MAJOR change requires
the real-browser journey suite (``scripts/ci/major_browser_smoke.py``, #2354).
That line fails safe to ``true`` in the same way.
"""
from __future__ import annotations

import argparse
import re
import subprocess

_PART = re.compile(r"^(MAJOR|MINOR|PATCH)\s*=\s*(\d+)\s*$", re.MULTILINE)


def _major_minor(text: str) -> tuple[int, int]:
    found = {m.group(1): int(m.group(2)) for m in _PART.finditer(text)}
    if set(found) != {"MAJOR", "MINOR", "PATCH"}:
        raise ValueError("incomplete version constants")
    return found["MAJOR"], found["MINOR"]


def _major(text: str) -> int:
    return _major_minor(text)[0]


def _version_source(ref: str) -> str:
    return subprocess.check_output(
        ["git", "show", f"{ref}:src/version.py"], text=True)


def classify(before: str, after: str) -> str:
    """Return ``minor_major`` when MAJOR or MINOR changed, else ``patch``."""
    try:
        before_mm = _major_minor(_version_source(before))
        after_mm = _major_minor(_version_source(after))
    except (subprocess.CalledProcessError, ValueError, OSError):
        return "minor_major"
    return "minor_major" if before_mm != after_mm else "patch"


def major_changed(before: str, after: str) -> bool:
    """Whether MAJOR changed; unreadable versions fail safe to ``True``."""
    try:
        return _major(_version_source(before)) != _major(_version_source(after))
    except (subprocess.CalledProcessError, ValueError, OSError):
        return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--before", required=True, help="range start commit")
    parser.add_argument("--after", required=True, help="range end commit")
    args = parser.parse_args(argv)
    print(f"class={classify(args.before, args.after)}")
    print(f"major={'true' if major_changed(args.before, args.after) else 'false'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
