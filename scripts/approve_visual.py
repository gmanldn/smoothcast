#!/usr/bin/env python3
"""Owner-only: review a PR's protected visual delta and approve it (#8746).

    python3 scripts/approve_visual.py 8537

Shows the exact change, asks you to retype the PR number, then adds its digest
to the coordinator service override and restarts the service. It refuses to run
without a terminal or inside an agent session; see docs/VISUAL_ACCEPTANCE.md.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "ci"))

import visual_approval  # noqa: E402

SERVICE = "smoothcast-integration.service"
OVERRIDE = Path.home() / ".config/systemd/user" / f"{SERVICE}.d" / "override.conf"
_LINE = re.compile(rf'(?m)^Environment="{visual_approval.APPROVAL_ENV}=([^"]*)"$')


def with_digest(text: str, token: str) -> str:
    """The override with *token* added to the approved digests, keeping the others."""
    found = _LINE.search(text)
    old = found[1].split() if found else []
    values = old if token in old else [*old, token]
    line = f'Environment="{visual_approval.APPROVAL_ENV}={" ".join(values)}"'
    if found:
        return text[:found.start()] + line + text[found.end():]
    head = text if "[Service]" in text else text + "[Service]\n"
    return head.rstrip("\n") + "\n" + line + "\n"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], text=True, capture_output=True, check=True).stdout.strip()


def main(argv: list[str]) -> int:
    if len(argv) != 1 or not argv[0].isdigit():
        print(__doc__)
        return 2
    if not sys.stdin.isatty() or os.environ.get("CLAUDECODE"):
        print("approval is the owner's: run this yourself in a terminal")
        return 2
    number = argv[0]
    git("fetch", "-q", "--no-tags", "origin", "+refs/heads/develop:refs/remotes/origin/develop",
        f"refs/pull/{number}/head")
    head = git("ls-remote", "origin", f"refs/pull/{number}/head").split()[0]
    base = git("rev-parse", "origin/develop")
    tree = git("merge-tree", "--write-tree", "--no-messages", base, head).splitlines()[0]
    delta = visual_approval.protected_delta(git, base, tree)
    if not delta:
        print(f"PR #{number} changes nothing protected; no approval needed")
        return 0
    print(git("diff", base, tree, "--", *visual_approval.PROTECTED))
    token = visual_approval.digest(delta)
    print(f"\nPR #{number} at {head[:12]}, digest {token}")
    if input(f"Type {number} to approve this exact change: ").strip() != number:
        print("not approved")
        return 1
    OVERRIDE.parent.mkdir(parents=True, exist_ok=True)
    before = OVERRIDE.read_text(encoding="utf-8") if OVERRIDE.exists() else ""
    OVERRIDE.write_text(with_digest(before, token), encoding="utf-8")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "restart", SERVICE], check=True)
    print("approved; the coordinator has restarted")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
