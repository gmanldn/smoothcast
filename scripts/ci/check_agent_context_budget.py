#!/usr/bin/env python3
"""Fast pre-merge guard: agent context files stay under their character caps (#3891).

Mirrors tests/test_agent_context.py (AGENTS.md < 3500) and
scripts/agent_context.py MAX_READ_CHARS (efficiency.md < 9000) so a PR fails
before the budget first fails on develop. Stdlib only, no network.
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
CAPS = {"AGENTS.md": 3500, "docs/agents/efficiency.md": 9000}


def check(root: Path = ROOT, caps: dict = CAPS) -> list:
    problems = []
    for name, cap in caps.items():
        size = len((root / name).read_text(encoding="utf-8"))
        if size >= cap:
            problems.append(f"{name} is {size} chars; must stay under {cap}")
    return problems


def main() -> int:
    problems = check()
    for problem in problems:
        print(f"::error::{problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
