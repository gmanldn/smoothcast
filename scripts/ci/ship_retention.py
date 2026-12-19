"""Ship-time test-retention gate: refuse what the coordinator would refuse (#8387).

The integration coordinator holds a PR that removes or reparameterises a test scope, or adds an
unregistered browser suite, and only the author can fix it. Running the same ``preserve_tests``
audit here, against the merge-base with develop, lets the author fix it before the PR is queued.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_pr_identity import preserve_tests  # noqa: E402
from check_version_history import VersionHistoryError  # noqa: E402


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()


def main() -> int:
    try:
        head = _git("rev-parse", "HEAD")
        base = _git("merge-base", "origin/develop", head)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"test-retention: skipped, no develop merge-base ({type(exc).__name__})")
        return 0  # the coordinator remains the authority; never block a ship on missing refs
    if base == head:
        return 0
    try:
        preserve_tests(base, head)
    except VersionHistoryError as exc:
        print(f"test-retention: the coordinator would hold this PR: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
