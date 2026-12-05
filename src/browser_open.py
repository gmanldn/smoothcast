"""Open the web UI in a browser, preferably the default one. GTK-free (#2007 cutover).

The URL is always printed first by the caller; this module adds an opt-in app-mode
window (``SMOOTHCAST_APP_WINDOW=1``: a Chromium-family ``--app=URL`` window) and a
clear "open this URL" line when nothing could be opened (headless host, no browser).
"""
from __future__ import annotations

import os
import json
import shutil
import subprocess
import sys
import time
import webbrowser
from collections.abc import Callable, Mapping

APP_ENV = "SMOOTHCAST_APP_WINDOW"
BROWSER_FREE_ENV = "SMOOTHCAST_NO_BROWSER"  # same name as daemon_launch.BROWSER_FREE_ENV
MARKER_NAME = "browser-open.json"
OPEN_TTL_S = 120.0
_LINUX = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
          "microsoft-edge", "brave-browser")
_WINDOWS = (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe")
_MACOS = ("Google Chrome", "Microsoft Edge", "Chromium")


def app_command(url: str, *, platform: str, env: Mapping[str, str],
                which: Callable[[str], str | None]) -> list[str] | None:
    """Command for an app-mode window, or None when no Chromium-family browser is found."""
    if platform == "darwin":
        if which("open") is None:
            return None
        for app in _MACOS:
            if os.path.isdir(f"/Applications/{app}.app"):
                return ["open", "-na", app, "--args", f"--app={url}"]
        return None
    if platform.startswith("win"):
        for key in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData"):
            base = env.get(key)
            for rel in _WINDOWS:
                if base and os.path.isfile(os.path.join(base, rel)):
                    return [os.path.join(base, rel), f"--app={url}"]
        return None
    for name in _LINUX:
        found = which(name)
        if found:
            return [found, f"--app={url}"]
    return None


def make_opener(*, which: Callable[[str], str | None] = shutil.which,
                platform: str = sys.platform, env: Mapping[str, str] | None = None,
                popen: Callable | None = subprocess.Popen,
                web_open: Callable[[str], bool] = webbrowser.open) -> Callable[[str], bool]:
    """Return ``opener(url) -> bool`` that never raises and never leaves the user stuck."""
    environment = os.environ if env is None else env

    def opener(url: str) -> bool:
        if not url.startswith(("http://", "https://")):
            return False
        opened = False
        if environment.get(APP_ENV) == "1" and popen is not None:
            command = app_command(url, platform=platform, env=environment, which=which)
            if command:
                try:
                    popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL)
                    opened = True
                except (OSError, ValueError):
                    opened = False
        if not opened:
            try:
                opened = bool(web_open(url))
            except Exception:  # noqa: BLE001 - a missing browser must never break the launch
                opened = False
        if not opened:
            print(f"SmoothCast: no browser could be opened. Open this URL in a browser: {url}",
                  file=sys.stderr, flush=True)
        return opened

    return opener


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


def launch_opener() -> Callable[[str], bool]:
    """The opener every launcher uses: the platform opener, at most once per launch."""
    return single_open(make_opener())
