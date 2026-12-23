#!/usr/bin/env python3
"""Write ``~/.local/bin/smoothcast`` so it finds the installed launcher at run time (#7332).

A shim that hard-codes the install root breaks when the root is renamed (the capitalised
``SmoothCast`` default was retired for ``smoothcast``). This shim reads the registered
location, then the canonical root, then the retired one, and fails with a clear message.
Idempotent: a shim already identical is left alone; a foreign file is never overwritten
unless ``--force`` is given.
"""
from __future__ import annotations

import argparse
import os
import stat
import sys
from pathlib import Path

SHIM = """#!/bin/sh
# Managed by scripts/install_cli_shim.py (#7332): resolves the install root at run time.
ptr="${XDG_CONFIG_HOME:-$HOME/.config}/smoothcast/install-location"
root=""
[ -r "$ptr" ] && root="$(head -n 1 "$ptr")"
for candidate in "$root" "$HOME/.local/opt/smoothcast" "$HOME/.local/opt/SmoothCast"; do
    if [ -n "$candidate" ] && [ -f "$candidate/sc.py" ]; then
        exec python3 "$candidate/sc.py" "$@"
    fi
done
echo "smoothcast: no installed launcher found (looked under the registered, ~/.local/opt/smoothcast and ~/.local/opt/SmoothCast roots)" >&2
exit 127
"""
MARK = "Managed by scripts/install_cli_shim.py"


def install(home: Path, *, force: bool = False) -> str:
    target = home / ".local" / "bin" / "smoothcast"
    if target.is_symlink():
        return "symlink_left_alone"
    if target.exists():
        current = target.read_text(encoding="utf-8", errors="replace")
        if current == SHIM:
            return "unchanged"
        # A stale launcher that exec's a fixed path is ours to repair; anything else is not.
        if not (MARK in current or "/.local/opt/SmoothCast/sc.py" in current or force):
            return "foreign_file_left_alone"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(".smoothcast.tmp")
    tmp.write_text(SHIM, encoding="utf-8")
    tmp.chmod(tmp.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    os.replace(tmp, target)
    return "written"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--home", type=Path, default=Path.home())
    args = parser.parse_args(argv)
    print(install(args.home, force=args.force))
    return 0


if __name__ == "__main__":
    sys.exit(main())
