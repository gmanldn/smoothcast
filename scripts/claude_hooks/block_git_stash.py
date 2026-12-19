#!/usr/bin/env python3
"""Claude Code PreToolUse hook: refuse ``git stash`` commands that write the stash (#3562).

Every worktree of a clone shares one ``refs/stash``. With dozens of agents in
parallel worktrees, ``git stash pop`` can apply (and drop) another agent's
entry. Use a temporary commit or ``git diff > file`` instead. Read-only
``git stash list`` and ``git stash show`` stay allowed.

Protocol (Claude Code hooks): the tool call arrives as JSON on stdin; exit code
2 blocks the call and returns stderr to the agent; any other exit allows it.
A guard against accidents, not a security boundary: it fails open on input it
cannot parse. Pure stdlib.
"""
from __future__ import annotations

import json
import re
import shlex
import sys

READ_ONLY = frozenset({"list", "show"})
_SEPARATORS = re.compile(r"&&|\|\||[;|&\n()`]|\$\(")
# git options that take a value before the subcommand (git -C dir stash ...)
_GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})

MESSAGE = (
    "Blocked: `git stash` writes the stash that every worktree of this clone shares "
    "(one refs/stash), so another agent's pop can take your entry or you can pop theirs. "
    "Use a temporary commit (git commit -m 'wip' then git reset --soft HEAD^) or "
    "`git diff > file` and `git apply file` instead (docs/agents/workflow.md)."
)


def _stash_writes(segment: str) -> bool:
    try:
        tokens = shlex.split(segment, posix=True)
    except ValueError:
        return False
    while tokens and re.match(r"[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
        tokens.pop(0)
    if not tokens or tokens[0].rsplit("/", 1)[-1] != "git":
        return False
    args = tokens[1:]
    while args and args[0].startswith("-"):
        option = args.pop(0)
        if option in _GIT_VALUE_OPTIONS and args:
            args.pop(0)
    if not args or args[0] != "stash":
        return False
    rest = [a for a in args[1:] if not a.startswith("-")]
    return not (rest and rest[0] in READ_ONLY)


def blocked(command: str) -> bool:
    return any(_stash_writes(part) for part in _SEPARATORS.split(command or ""))


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        command = payload.get("tool_input", {}).get("command", "")
    except (ValueError, AttributeError):
        return 0
    if isinstance(command, str) and blocked(command):
        print(MESSAGE, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
