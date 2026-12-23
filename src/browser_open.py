"""Open the web UI in a browser, preferably the default one. GTK-free (#2007 cutover).

The URL is always printed first by the caller; this module adds an opt-in app-mode
window (``SMOOTHCAST_APP_WINDOW=1``: a Chromium-family ``--app=URL`` window) and a
clear "open this URL" line when nothing could be opened (headless host, no browser).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import webbrowser
from collections.abc import Callable, Mapping

from browser_single_open import BROWSER_FREE_ENV, MARKER_NAME, OPEN_TTL_S, marker_path, single_open  # noqa: F401 - re-exported

APP_ENV = "SMOOTHCAST_APP_WINDOW"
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


def launch_opener() -> Callable[[str], bool]:
    """The opener every launcher uses: the platform opener, at most once per launch."""
    return single_open(make_opener())
