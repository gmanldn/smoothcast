"""One place that decides where SmoothCast keeps files (ARCH-13, #701).

Pure and GTK-free: no I/O except optionally creating a directory on request.
The directory names match the existing layout (``cast-control``), so adopting
this module never moves a user's data.
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

APP_DIR = "cast-control"
CONFIG_HOME_ENV = "XDG_CONFIG_HOME"  # name only: for code that inspects another process's environment
MEDIA_WORKER_ENV = "SMOOTHCAST_MEDIA_WORKER"


def _env_dir(name: str, fallback: Path) -> Path:
    value = os.environ.get(name, "")
    # XDG says a relative value must be ignored.
    return Path(value) if value and os.path.isabs(value) else fallback


def home() -> Path:
    """The user's home folder; the only sanctioned ``Path.home()`` call site (#701)."""
    return Path.home()


def account_home() -> Path | None:
    """The home folder in the account database, which HOME can hide; None when there is none.

    For hiding the user's name in output only. App files always follow ``home()``.
    """
    try:
        import pwd
        found = Path(pwd.getpwuid(os.getuid()).pw_dir)
    except (ImportError, AttributeError, KeyError):  # Windows, or an account with no entry
        return None
    return found if found.is_absolute() and found.name else None  # "/" would match every path


def _spelled(name: str) -> str:
    """Pattern for one folder name, also as FFmpeg's filter escaping or JSON writes it."""
    found = []
    for index, char in enumerate(name):
        pattern = re.escape(char)
        if not char.isascii():
            pattern = f"(?:{pattern}|{re.escape(json.dumps(char)[1:-1])})"
        elif index and char in ":',;[]":
            pattern = r"\\*" + pattern
        found.append(pattern)
    return "".join(found)


def _home_pattern(folder: str) -> str | None:
    windows = "\\" in folder
    parts = re.split(r"[\\/]+" if windows else "/+", folder.rstrip("\\/"))
    if len(parts) < 2:  # nothing, "/" or a bare drive would match every path
        return None
    # A network folder starts with separators: begin only at the first, or a long run is slow.
    start = r"(?<![\\/])" if windows and not parts[0] else ""
    pattern = start + (r"[\\/]+" if windows else "/").join(map(_spelled, parts))
    return f"(?i:{pattern})" if windows else pattern


def hide_home(text: str, folders: Iterable[str], shown: Callable[[str], str], char: str = r"""[^\s"']""") -> str:
    """Replace each path that starts with one of ``folders`` by ``shown(what follows the folder)``.

    The rest of the path (characters matching ``char``) goes too, so no later rule has to recognise
    what is left, and a longer name ("Johnny" for "John") is hidden the same way. Paths joined
    without a space or quote go as one, and ``shown`` gets what follows the last folder: a name
    with a space would otherwise end the first path half-way through the second. A Windows folder
    is found with any number of "\\" or "/" between its names and in any case (#10330).
    """
    found = filter(None, map(_home_pattern, sorted(set(folders), key=len, reverse=True)))
    home = "|".join(found)
    if not home:
        return text
    folder = re.compile(home)
    return re.sub(f"(?:{home})(?:{home}|{char})*", lambda path: shown(folder.split(path[0])[-1]), text)


def config_dir(home: Path | None = None) -> Path:
    home = home or Path.home()
    if sys.platform == "win32":
        return _env_dir("APPDATA", home / "AppData" / "Roaming") / APP_DIR
    return _env_dir("XDG_CONFIG_HOME", home / ".config") / APP_DIR


def cache_dir(home: Path | None = None) -> Path:
    home = home or Path.home()
    if sys.platform == "win32":
        return _env_dir("LOCALAPPDATA", home / "AppData" / "Local") / APP_DIR / "cache"
    return _env_dir("XDG_CACHE_HOME", home / ".cache") / APP_DIR


def media_worker_id() -> str | None:
    """Read the immutable launch namespace; a malformed value never means shared."""
    value = os.environ.get(MEDIA_WORKER_ENV)
    if value is not None and not re.fullmatch(r"[0-9a-f]{32}", value):
        raise ValueError("invalid media worker namespace")
    return value


def hls_cache_dir(home: Path | None = None) -> Path:
    """Keep the historical root unless an explicit worker namespace is supplied.

    The launcher must assign the same unique namespace to the worker and all
    its helpers before imports. It is a cache partition, not an ownership
    credential. Never move an existing live stream into a new partition.
    """
    home = home or Path.home()
    root = home / ".cache" / APP_DIR
    worker = media_worker_id()
    return root / "media-workers" / worker if worker is not None else root


def legacy_cache_dir(home: Path | None = None) -> Path:
    """Old ``~/.cache/smoothcast`` location, for lossless one-time migrations."""
    home = home or Path.home()
    return _env_dir("XDG_CACHE_HOME", home / ".cache") / "smoothcast"


def data_dir(home: Path | None = None) -> Path:
    home = home or Path.home()
    if sys.platform == "win32":
        return _env_dir("LOCALAPPDATA", home / "AppData" / "Local") / APP_DIR
    return _env_dir("XDG_DATA_HOME", home / ".local" / "share") / APP_DIR


def state_dir(home: Path | None = None) -> Path:
    """Per-user durable state that can be regenerated separately from config."""
    home = home or Path.home()
    if sys.platform == "win32":
        return _env_dir("APPDATA", home / "AppData" / "Roaming") / APP_DIR
    return _env_dir("XDG_STATE_HOME", home / ".local" / "state") / APP_DIR


def install_state_dir(home: Path | None = None) -> Path:
    """Stable per-install database directory, outside versioned app files.

    Keep macOS' conventional Application Support location while honoring an
    explicitly configured XDG state root. Other platforms use ``state_dir``.
    """
    home = home or Path.home()
    if sys.platform == "darwin" and not os.environ.get("XDG_STATE_HOME"):
        return home / "Library" / "Application Support" / APP_DIR
    return state_dir(home)


def runtime_dir(home: Path | None = None) -> Path:
    """Per-user runtime files; fall back to private cache when unavailable."""
    home = home or Path.home()
    if sys.platform == "win32":
        return _env_dir("LOCALAPPDATA", home / "AppData" / "Local") / APP_DIR / "runtime"
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if runtime and os.path.isabs(runtime):
        return Path(runtime) / APP_DIR
    return cache_dir(home) / "runtime"


def ensure_private(path: Path) -> Path:
    """Create ``path`` (and parents) with owner-only permissions where supported."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path
