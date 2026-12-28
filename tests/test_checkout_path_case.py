"""Tracked paths must be representable on case-insensitive filesystems."""
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def case_collisions(paths):
    # Check every prefix: differently cased directories can also alias a file.
    spellings = {}
    collisions = set()
    for path in sorted(paths):
        parts = path.split("/")
        for end in range(1, len(parts) + 1):
            prefix = "/".join(parts[:end])
            previous = spellings.setdefault(prefix.casefold(), prefix)
            if previous != prefix:
                collisions.add((previous, prefix))
    return sorted(collisions)


@pytest.mark.parametrize("paths,expected", [
    ([".github/PULL_REQUEST_TEMPLATE.md", ".github/pull_request_template.md"],
     [(".github/PULL_REQUEST_TEMPLATE.md", ".github/pull_request_template.md")]),
    (["Docs/a.md", "docs/b.md"], [("Docs", "docs")]),
    (["Assets", "assets/image.png"], [("Assets", "assets")]),
    (["docs/a.md", "docs/b.md", "src/a.py"], []),
])
def test_case_collision_detection(paths, expected):
    assert case_collisions(paths) == expected


def test_tracked_paths_have_no_case_collisions():
    # The index lists both names even if the Windows working tree aliases them.
    output = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT, timeout=15)
    paths = [os.fsdecode(path) for path in output.split(b"\0") if path]
    assert paths, "empty Git index cannot establish checkout portability"
    assert not case_collisions(paths), "tracked path case collisions: " + repr(case_collisions(paths))
