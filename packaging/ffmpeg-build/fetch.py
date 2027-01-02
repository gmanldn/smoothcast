#!/usr/bin/env python3
"""Download the pinned FFmpeg sources and refuse any file that is not exactly the listed one (#10494)."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time
import urllib.request

LIST = Path(__file__).with_name("sources.json")


class Refused(RuntimeError):
    """A download is not the file the list names."""


def sources(path: Path = LIST) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["sources"]


def verify(data: bytes, source: dict) -> None:
    if len(data) != source["size"] or hashlib.sha256(data).hexdigest() != source["sha256"]:
        raise Refused(f"{source['file']} is not the pinned file; do not build with it")


def download(source: dict) -> bytes:
    if not source["url"].startswith("https://"):
        raise Refused(f"{source['name']}: only https sources")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(source["url"], timeout=60) as reply:
                return reply.read(source["size"] + 1)
        except OSError:
            if attempt == 2:
                raise
            time.sleep(5)
    raise AssertionError("unreachable")


def fetch(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for source in sources():
        target = folder / source["file"]
        data = target.read_bytes() if target.is_file() else download(source)
        verify(data, source)
        target.write_bytes(data)
        print(f"verified {source['name']} {source['version']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    try:
        fetch(parser.parse_args().folder)
    except (Refused, OSError) as exc:
        print(f"fetch failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
