#!/usr/bin/env python3
"""Fetch this machine's own download programs from GitHub, as a source install does, into an empty folder (#10881).

    fetch_link_tools.py

Ends with 0 when every program came and was the pinned file, 1 when GitHub gave something else, and 3
when GitHub was not reached: then nothing was checked. Hosted Linux workers only; starts no program.
"""
from __future__ import annotations

import os
from pathlib import Path
import ssl
import sys
import tempfile
import time
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
import catalogue_https
import link_tools

ATTEMPTS, PAUSE = 3, 10.0
WRONG, NOT_REACHED = 1, 3


def unreachable() -> str:
    """Why no connection to the server is possible now; empty when one is."""
    host = urlsplit(link_tools.SOURCE).hostname
    connection = catalogue_https._PinnedHTTPS(host, time.monotonic() + 20, lambda: False)
    try:
        connection.connect()
    except ssl.SSLError:
        return ""  # something answered
    except OSError as exc:
        return f"{host}: {exc}"
    finally:
        connection.close()
    return ""


def fetch(name: str) -> int:
    for attempt in range(ATTEMPTS):
        if attempt:
            time.sleep(PAUSE)
        try:
            path = Path(link_tools.fetch(name))
        except link_tools.FetchError as exc:
            reason, away = f"{exc} ({exc.__cause__ or 'wrong content'})", unreachable()
            continue
        print(f"{name}: the pinned file, {path.stat().st_size} bytes")
        return 0
    if away:
        print(f"::error title=GitHub was not reached::{name} was not checked. {away}")
        return NOT_REACHED
    print(f"::error title=GitHub no longer gives the pinned file::{reason}")
    return WRONG


def main() -> int:
    with tempfile.TemporaryDirectory() as folder:
        os.environ["XDG_DATA_HOME"] = folder
        results = {name: fetch(name) for name in link_tools.OWN}
    return WRONG if WRONG in results.values() else max(results.values())


if __name__ == "__main__":
    raise SystemExit(main())
