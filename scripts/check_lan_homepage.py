#!/usr/bin/env python3
"""Explicit native LAN homepage acceptance; never run automatically in CI."""
from __future__ import annotations

import shutil
import subprocess
import sys

URL = "http://smoothcast.local/"
TITLE = b"<title>SmoothCast</title>"


def main() -> int:
    wget = shutil.which("wget")
    if not wget:
        print("NOT VERIFIED: wget is unavailable; use the installed native LAN verifier.", file=sys.stderr)
        return 2
    try:
        result = subprocess.run(
            [wget, "--no-proxy", "--timeout=5", "--tries=1", "--max-redirect=1", "-qO-", URL],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"FAIL: {URL} could not be fetched ({type(exc).__name__}).", file=sys.stderr)
        return 1
    if result.returncode != 0 or TITLE not in result.stdout:
        print(f"FAIL: {URL} did not return the SmoothCast homepage; wget exit={result.returncode}.",
              file=sys.stderr)
        return 1
    print(f"PASS: {URL} returned the SmoothCast homepage.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
