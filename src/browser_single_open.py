"""One browser tab per interactive launch (#3841). GTK-free; split from ``browser_open``."""
from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable, Mapping

BROWSER_FREE_ENV = "SMOOTHCAST_NO_BROWSER"  # same name as daemon_launch.BROWSER_FREE_ENV
MARKER_NAME = "browser-open.json"
OPEN_TTL_S = 120.0


def marker_path() -> "os.PathLike[str]":
    import paths
    return paths.state_dir() / MARKER_NAME


def single_open(opener: Callable[[str], bool], *, marker=None, ttl: float = OPEN_TTL_S,
                clock: Callable[[], float] = time.time,
                env: Mapping[str, str] | None = None) -> Callable[[str], bool]:
    """Wrap ``opener`` so one interactive launch raises at most one tab (#3841).

    Two launchers racing (the desktop entry plus the installer's own launch step, a double
    click, a lost start race that attaches) share a per-user marker: a second open within
    ``ttl`` seconds is skipped and the URL is only printed. A headless/quiet environment
    (``SMOOTHCAST_NO_BROWSER``) never opens. A marker that cannot be read or written never
    blocks the launch: the page opens rather than leaving the user stuck.
    """
    environment = os.environ if env is None else env

    def guarded(url: str) -> bool:
        if environment.get(BROWSER_FREE_ENV):
            print(f"SmoothCast web UI: {url}", file=sys.stderr, flush=True)
            return False
        path = marker if marker is not None else marker_path()
        now = clock()
        try:
            recent = json.loads(open(path, encoding="utf-8").read())
            age = now - float(recent["at"])
            if 0 <= age < ttl:
                print(f"SmoothCast: a tab was just opened ({age:.0f} s ago); not opening another. "
                      f"Web UI: {url}", file=sys.stderr, flush=True)
                return True
        except (OSError, ValueError, KeyError, TypeError):
            pass
        opened = opener(url)
        if opened:
            try:
                os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
                temporary = f"{path}.{os.getpid()}.tmp"
                with open(temporary, "w", encoding="utf-8") as handle:
                    json.dump({"at": now, "url": url}, handle)
                os.replace(temporary, path)
            except OSError:
                pass
        return opened

    return guarded
