"""Final success report for the setup tools: location, version, latest commit date, two-word name.

Stdlib only and read-only: it runs with the bootstrap Python on Linux, macOS and Windows,
reads identity straight from the installed checkout (no Git, no network, no import of the
app's dependencies) and never raises, so reporting cannot turn a good install into a failure.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

UNKNOWN = "unknown"


def _load(name: str, path: Path):
    """Load a module from an explicit file path without mutating ``sys.path``."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def facts(root: Path) -> dict[str, str]:
    """Version, latest commit date, codename and short commit for the install at ``root``."""
    out = {"location": str(root), "version": UNKNOWN, "commit_date": UNKNOWN,
           "name": UNKNOWN, "commit": UNKNOWN}
    src = Path(root) / "src"
    stale = {name: sys.modules.pop(name) for name in ("version", "commit_identity") if name in sys.modules}
    try:  # fresh load per root: a cached module from another checkout would mislabel this one
        commit_identity = _load("commit_identity", src / "commit_identity.py")
        version = _load("version", src / "version.py")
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
