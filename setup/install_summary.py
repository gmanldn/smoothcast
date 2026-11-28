"""Final success report for the setup tools: location, version, latest commit date, two-word name.

Stdlib only and read-only: it runs with the bootstrap Python on Linux, macOS and Windows,
reads identity straight from the installed checkout (no Git, no network, no import of the
app's dependencies) and never raises, so reporting cannot turn a good install into a failure.
"""
from __future__ import annotations

import sys
from pathlib import Path

UNKNOWN = "unknown"


def facts(root: Path) -> dict[str, str]:
    """Version, latest commit date, codename and short commit for the install at ``root``."""
    out = {"location": str(root), "version": UNKNOWN, "commit_date": UNKNOWN,
           "name": UNKNOWN, "commit": UNKNOWN}
    src = str(Path(root) / "src")
    added = src not in sys.path
    if added:
        sys.path.insert(0, src)
    stale = {name: sys.modules.pop(name) for name in ("version", "commit_identity") if name in sys.modules}
    try:  # fresh import per root: a cached module from another checkout would mislabel this one
        import commit_identity
        import version
        out["version"] = version.label()
        revision = version.read_checkout_revision(Path(root))
        if revision:
            out["commit"] = revision[:12]
            out["name"] = commit_identity.codename(revision) or UNKNOWN
            out["commit_date"] = commit_identity.read_checkout_commit_date(Path(root), revision) or UNKNOWN
    except Exception:  # noqa: BLE001 - a report must never fail the install
        pass
    finally:
        for name in ("version", "commit_identity"):
            sys.modules.pop(name, None)
        sys.modules.update(stale)
        if added and src in sys.path:
            sys.path.remove(src)
    return out


def lines(root: Path, *, checked: bool = False) -> list[str]:
    f = facts(root)
    return [
        "SUCCESS: SmoothCast is verified and ready." if checked else "SUCCESS: SmoothCast is installed and ready.",
        f"  Install location : {f['location']}",
        f"  Install version  : {f['version']}",
        f"  Latest commit    : {f['commit_date']} ({f['commit']})",
        f"  Install name     : {f['name']}",
    ]


def report(root: Path, *, checked: bool = False) -> None:
    print("\n".join(lines(root, checked=checked)), flush=True)
