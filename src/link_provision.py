"""One-step owner provisioning of the reference link-acquisition launcher (#588).

Writes a tiny absolute-path wrapper around ``scripts/link_sandbox_bwrap.py`` into
the owner's config directory. Writing it is *not* trust: the provider still
advertises only after ``--link-check --qualify`` passes for this exact file, and
nothing is enabled for guests until the owner turns a provider on. GTK-free.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys

import frozen_runtime
import store


def _sandbox_root() -> Path:
    """Folder holding ``scripts`` and ``src`` for the launchers.

    A package carries its own copy in ``sandbox`` (SmoothCast.spec), away from
    the bundled Python modules, so the launchers never import those.
    """
    bundle = getattr(sys, "_MEIPASS", None)
    if frozen_runtime.is_frozen() and bundle:
        return Path(bundle) / "sandbox"
    return Path(__file__).resolve().parent.parent


_SCRIPT = _sandbox_root() / "scripts" / "link_sandbox_bwrap.py"
# A package's own executable is not a Python interpreter. Never taken from PATH.
_SYSTEM_PYTHON = Path("/usr/bin/python3")
_MIN_PYTHON = 10
_PEER_MARKER = "# SmoothCast peer network v1\n"
_PEER_PACKAGES = {"unshare": "util-linux", "slirp4netns": "slirp4netns", "nft": "nftables", "ip": "iproute2"}
_PEER_TOOLS = tuple(_PEER_PACKAGES)
# Debian keeps nft here, outside a desktop user's and a user service's PATH.
# scripts/link_sandbox_peer.py searches the same folders.
_ADMIN_DIRS = ("/usr/sbin", "/sbin")


def _peer_tool(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for folder in _ADMIN_DIRS:
        path = Path(folder) / name
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def interpreter() -> str:
    """The Python that runs the launchers and the probe; empty when there is none to trust.

    A source install uses its own. A package uses the distribution's, and only a
    root-owned one that no other account can change.
    """
    if not frozen_runtime.is_frozen():
        return sys.executable or ""
    try:
        real = _SYSTEM_PYTHON.resolve(strict=True)
        info = real.stat()
        version = re.fullmatch(r"python3\.(\d+)", real.name)
        trusted = (version is not None and int(version[1]) >= _MIN_PYTHON
                   and real.parent == _SYSTEM_PYTHON.parent.resolve()
                   and stat.S_ISREG(info.st_mode) and info.st_uid == 0
                   and not info.st_mode & 0o022 and os.access(real, os.X_OK))
    except (OSError, RuntimeError):
        return ""
    return str(real) if trusted else ""


def unsupported_platform() -> str:
    """Name of a system with no bundled launcher at all, or empty on Linux."""
    if sys.platform.startswith("linux"):
        return ""
    if sys.platform.startswith(("win", "cygwin")):
        return "Windows"
    return "macOS" if sys.platform == "darwin" else "this system"


# Ubuntu's AppArmor setting is on, and these are what it refuses on this computer.
_UBUNTU_DOWNLOADS = ("Ubuntu's AppArmor setting blocks the isolated space magnet downloads need, "
                     "so they are not available on Ubuntu yet")
_UBUNTU_SEARCH_WORKS = "; magnet search is not affected"
_UBUNTU_ALL = ("Ubuntu's AppArmor setting blocks the isolated space magnet search and downloads need, "
               "so neither is available on this Ubuntu version yet")
_refused: dict[tuple[str, ...], bool] = {}


def _namespace_refused(command: tuple[str, ...]) -> bool:
    """Whether the system denies this harmless namespace test; asked once per process."""
    if command not in _refused:
        try:
            done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE, timeout=5, check=False,
                                  env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
            _refused[command] = done.returncode != 0 and (
                b"Operation not permitted" in done.stderr or b"Permission denied" in done.stderr)
        except (OSError, subprocess.SubprocessError):
            _refused[command] = False  # another fault; the isolation test reports it
    return _refused[command]


def namespace_block() -> str:
    """What Ubuntu's AppArmor setting rules out here: "", "downloads" or "all" (#9905).

    Tests the system itself, so a computer whose owner allows the bundled
    launchers is not refused. It decides only what is offered: a launcher still
    has to pass the isolation test.
    """
    if unsupported_platform() or os.environ.get("SMOOTHCAST_LINK_SANDBOX"):
        return ""
    import link_sandbox_probe
    if not link_sandbox_probe.namespaces_limited():
        return ""
    bwrap, unshare = shutil.which("bwrap"), _peer_tool("unshare")
    if bwrap and _namespace_refused((bwrap, "--ro-bind", "/", "/", "--unshare-net", "--", "/bin/true")):
        return "all"
    if unshare and _namespace_refused((unshare, "--user", "--map-root-user", "--net", "--", "/bin/true")):
        return "downloads"
    return ""


def namespace_block_text(block: str) -> str:
    if block == "downloads":
        return _UBUNTU_DOWNLOADS + (_UBUNTU_SEARCH_WORKS if shutil.which("bwrap") else "")
    return _UBUNTU_ALL if block else ""


def wrapper_path() -> Path:
    import paths
    return paths.config_dir() / "link-sandbox"


def _wrapper_body(*, peer=False) -> str:
    """Bind the wrapper to the current policy, interpreter and sandbox binary."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise FileNotFoundError("bubblewrap is missing")
    binary = Path(bwrap).resolve(strict=True)
    python = interpreter()
    if not python:
        raise FileNotFoundError("Python for the launcher is missing")
    policy = hashlib.sha256()
    modules = _SCRIPT.parent.parent / "src"
    sources = [_SCRIPT, modules / "link_egress.py", binary]
    prepare = ""
    command = [python]
    if frozen_runtime.is_frozen():
        # Every new package must qualify again, even with identical launchers.
        policy.update((frozen_runtime.build_commit() or "").encode("ascii"))
        sources += [modules / "task_runtime.py", Path(python)]
        # The bundle's private libraries must not reach system tools, nor the
        # user's PYTHON* settings and site folder the launcher.
        prepare = "unset LD_LIBRARY_PATH\n"
        command.append("-EsB")
    script = _SCRIPT
    if peer:
        script = _SCRIPT.with_name("link_sandbox_peer.py")
        sources.extend([script, Path(python).resolve(strict=True)])
        for tool in _PEER_TOOLS:
            path = _peer_tool(tool)
            if not path:
                raise FileNotFoundError(tool + " is missing")
            sources.append(Path(path).resolve(strict=True))
    for source in sources:
        policy.update(str(source).encode("utf-8"))
        policy.update(b"\0")
        policy.update(hashlib.sha256(source.read_bytes()).digest())
    marker = _PEER_MARKER if peer else ""
    return (f"#!/bin/sh\n{marker}# SmoothCast policy {policy.hexdigest()}\n"
            f"{prepare}exec {shlex.join([*command, str(script)])} \"$@\"\n")


def _matches(path: Path, body: str) -> bool:
    try:
        return (path.is_absolute() and not path.is_symlink() and path.is_file()
                and os.access(path, os.X_OK)
                and path.stat().st_size == len(body.encode("utf-8"))
                and path.read_text(encoding="utf-8") == body)
    except (OSError, UnicodeError):
        return False


def _peer_selected(path: Path) -> bool:
    """Remember an explicit owner choice across automatic setup and updates."""
    try:
        if path.is_symlink() or not path.is_file():
            return False
        with path.open("rb") as handle:
            return handle.read(256).startswith(("#!/bin/sh\n" + _PEER_MARKER).encode("ascii"))
    except OSError:
        return False


def is_peer_launcher(launcher: str) -> bool:
    path = wrapper_path()
    try:
        return (str(path) == launcher and _peer_selected(path)
                and not unsupported_reason(peer=True) and _matches(path, _wrapper_body(peer=True)))
    except (OSError, UnicodeError):
        return False


def default_launcher() -> str:
    """Return only a current bundled launcher, never a stale generation."""
    path = wrapper_path()
    peer = _peer_selected(path)
    if unsupported_reason(peer=peer):
        return ""
    try:
        return str(path) if _matches(path, _wrapper_body(peer=peer)) else ""
    except (OSError, UnicodeError):
        return ""


def unsupported_reason(*, peer=False) -> str:
    platform = unsupported_platform()
    if platform:
        return f"magnet search and downloads are not available in SmoothCast for {platform} yet"
    # Before any missing package: installing it could not help.
    block = namespace_block()
    if block == "all" or (peer and block):
        return namespace_block_text(block)
    python = interpreter()
    if peer:
        if os.geteuid() == 0:
            return "peer isolation must be set up as the unprivileged SmoothCast owner, not root"
        missing = [package for tool, package in _PEER_PACKAGES.items() if not _peer_tool(tool)]
        if not shutil.which("bwrap"):
            missing.insert(0, "bubblewrap")
        if not python and frozen_runtime.is_frozen():
            missing.append("python3")
        if missing:
            if not shutil.which("aria2c"):
                missing.append("aria2")  # the next refusal otherwise; ask once
            return ("install " + ", ".join(missing) + " on the SmoothCast computer (Debian or Ubuntu: sudo apt install "
                    + " ".join(missing) + "), then run BitTorrent setup again")
    if not shutil.which("bwrap"):
        return ("install bubblewrap (package 'bubblewrap'), then run 'smoothcast --link-check --setup'"
                + (". Ubuntu 24.04 blocks magnet search even then" if block else ""))
    if not python:
        return (f"install the system's own Python 3.{_MIN_PYTHON} or newer (package 'python3'), "
                "then run 'smoothcast --link-check --setup'" if frozen_runtime.is_frozen()
                else "cannot determine the Python interpreter path for the launcher")
    if not _SCRIPT.is_file():
        return "scripts/link_sandbox_bwrap.py is missing from this installation; reinstall SmoothCast"
    if peer and not _SCRIPT.with_name("link_sandbox_peer.py").is_file():
        return "peer launcher is missing; reinstall SmoothCast"
    return ""


def install(*, peer=None) -> tuple[bool, str]:
    """Create or refresh the wrapper, preserving the explicit peer selection."""
    path = wrapper_path()
    if peer is None:
        # Where Ubuntu refuses the peer launcher, keep the stricter one so search still works.
        peer = _peer_selected(path) and not namespace_block()
    reason = unsupported_reason(peer=peer)
    if reason:
        return False, reason
    try:
        # Preserve the qualification receipt across unchanged room restarts.
        body = _wrapper_body(peer=peer)
        path.parent.mkdir(parents=True, exist_ok=True)
        if _matches(path, body):
            return True, str(path)
        # Owner-only and executable, applied to the temp file before the rename so a
        # crash can never advertise a half-provisioned launcher.
        store.replace_bytes(path, body.encode("utf-8"), mode=0o700)
    except (OSError, UnicodeError) as exc:
        return False, f"could not write launcher: {exc}"
    return True, str(path)

