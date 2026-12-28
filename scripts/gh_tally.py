"""Opt-in per-process tally of GitHub calls by endpoint family (#5695).

Set ``SC_GH_TALLY=1`` and every gh call made through the ticket tooling is
counted by family (HTTP method plus path with numbers and the repository
collapsed); the tally is printed to stderr when the process exits. Unset, this
module counts and prints nothing. Only the family is kept: never bodies,
tokens or titles.
"""
from __future__ import annotations

import atexit
import collections
import os
import re
import sys
import threading
from typing import Sequence

_ENV = "SC_GH_TALLY"
_FLAGS_WITH_VALUE = {"-f", "-F", "--field", "--raw-field", "--input", "-H", "--header", "-q", "--jq",
                     "-t", "--template", "--cache", "-R", "--repo", "--hostname", "--json", "-L", "--limit"}
_counts: collections.Counter[str] = collections.Counter()
_lock = threading.Lock()
_registered = False


def enabled() -> bool:
    return os.environ.get(_ENV, "").strip().lower() not in ("", "0", "false", "off", "no")


def family(args: Sequence[str]) -> str:
    """Stable label for one gh invocation, e.g. ``GET issues/#/comments``."""
    args = [str(a) for a in args]
    if args and args[0] == "api":
        args = args[1:]
        method, path, skip = "GET", "", False
        for i, arg in enumerate(args):
            if skip:
                skip = False
                continue
            if arg in ("-X", "--method"):
                method = args[i + 1].upper() if i + 1 < len(args) else method
                skip = True
            elif arg in _FLAGS_WITH_VALUE:
                skip = True
                if arg in ("-f", "-F", "--field", "--raw-field", "--input") and method == "GET":
                    method = "POST"
            elif not arg.startswith("-") and not path:
                path = arg
        path = path.split("?", 1)[0].lstrip("/")
        path = re.sub(r"^repos/[^/]+/[^/]+/", "", path)
        path = re.sub(r"/\d+(?=/|$)", "/#", path)
        return f"{method} {path or '?'}"
    words = [a for a in args if not a.startswith("-")][:2]
    return "gh " + " ".join(words) if words else "gh ?"


def note(args: Sequence[str]) -> None:
    global _registered
    if not enabled():
        return
    with _lock:
        _counts[family(args)] += 1
        if not _registered:
            _registered = True
            atexit.register(report)


def report(stream=None) -> None:
    with _lock:
        rows = _counts.most_common()
    if not rows:
        return
    out = stream or sys.stderr
    print(f"gh call tally ({sum(n for _, n in rows)} calls):", file=out)
    for label, count in rows:
        print(f"  {count:5d}  {label}", file=out)


def reset() -> None:
    with _lock:
        _counts.clear()
