"""Final success report for the setup tools: location, version, latest commit date, two-word name.

Stdlib only and read-only: it runs with the bootstrap Python on Linux, macOS and Windows,
reads identity straight from the installed checkout (no Git, no network, no import of the
app's dependencies) and never raises, so reporting cannot turn a good install into a failure.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

UNKNOWN = "unknown"


# Resolve modules in the installed tree in a fresh interpreter. Do not replace
# the caller's cached modules or modify its import search path.
_IDENTITY_PROBE = """
import json
from pathlib import Path
import sys
import commit_identity
import version
root = Path(sys.argv[1])
revision = version.read_checkout_revision(root)
print(json.dumps({
    "version": version.label(),
    "commit": revision[:12] if revision else "unknown",
    "name": version.identity_label().rsplit(" - ", 1)[-1] if revision else "unknown",
    "commit_date": (commit_identity.read_checkout_commit_date(root, revision)
                    if revision else None) or "unknown",
}))
"""


def facts(root: Path) -> dict[str, str]:
    """Version, latest commit date, codename and short commit for the install at ``root``."""
    out = {"location": str(root), "version": UNKNOWN, "commit_date": UNKNOWN,
           "name": UNKNOWN, "commit": UNKNOWN}
    try:
        resolved = Path(root).resolve()
        # -E ignores Python environment overrides, -s excludes user site
        # packages, and -B keeps the installed checkout read-only.
        done = subprocess.run(
            [sys.executable, "-E", "-s", "-B", "-c", _IDENTITY_PROBE, str(resolved)],
            cwd=resolved / "src", stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", timeout=15, check=True,
        )
        result = json.loads(done.stdout)
        if isinstance(result, dict):
            for key in ("version", "commit_date", "name", "commit"):
                value = result.get(key)
                if isinstance(value, str) and value:
                    out[key] = value
    except Exception:  # noqa: BLE001 - a report must never fail the install
        pass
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
