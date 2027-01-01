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
import link_ubuntu_limit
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


def packaged_launcher() -> str:
    """The Windows package's own launcher program, which needs no Python; else empty (#10727)."""
    if sys.platform != "win32" or not frozen_runtime.is_frozen():
        return ""
    program = frozen_runtime.install_root() / "link-sandbox.exe"
    return str(program) if program.is_file() else ""


def magnets_unsupported() -> str:
    """Name of a system whose bundled launcher, if any, cannot do BitTorrent, or empty on Linux."""
    return unsupported_platform() or ("Windows" if packaged_launcher() else "")


def unsupported_platform() -> str:
    """Name of a system with no bundled launcher at all, or empty on Linux."""
    if sys.platform.startswith("linux") or packaged_launcher():
        return ""
    if sys.platform.startswith(("win", "cygwin")):
        return "Windows"
    return "macOS" if sys.platform == "darwin" else "this system"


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
        sources += [modules / "task_runtime.py", _SCRIPT.with_name("link_isolation_test.py"), Path(python)]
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
    command.append(str(script))
    helper = link_ubuntu_limit.helper(peer=peer)
    if helper:  # it starts the same interpreter and script, and accepts nothing else
        sources.append(helper)
        command = [str(helper), "peer" if peer else "http"]
    for source in sources:
        policy.update(str(source).encode("utf-8"))
        policy.update(b"\0")
        policy.update(hashlib.sha256(source.read_bytes()).digest())
    marker = _PEER_MARKER if peer else ""
    return (f"#!/bin/sh\n{marker}# SmoothCast policy {policy.hexdigest()}\n"
            f"{prepare}exec {shlex.join(command)} \"$@\"\n")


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
                and not _missing_part(peer=True) and _matches(path, _wrapper_body(peer=True)))
    except (OSError, UnicodeError):
        return False


def default_launcher() -> str:
    """Return only a current bundled launcher, never a stale generation.

    Reads files only. Callers that promise to run nothing else, such as
    ``--link-check --tools-only``, reach this; setup is what tests the system.
    """
    if program := packaged_launcher():
        return program
    path = wrapper_path()
    peer = _peer_selected(path)
    if _missing_part(peer=peer):
        return ""
    try:
        return str(path) if _matches(path, _wrapper_body(peer=peer)) else ""
    except (OSError, UnicodeError):
        return ""


def unsupported_reason(*, peer=False) -> str:
    """Why setup cannot work here, else empty. On a limited Ubuntu this tests the system once."""
    # Before any missing package: installing it could not help.
    block = "" if unsupported_platform() else link_ubuntu_limit.namespace_block()
    if block == "all" or (peer and block):
        return link_ubuntu_limit.namespace_block_text(block)
    return _missing_part(peer=peer, block=block)


def _missing_part(*, peer=False, block="") -> str:
    """The first thing this computer lacks, from file facts alone."""
    platform = magnets_unsupported() if peer else unsupported_platform()
    if platform:
        return f"magnet search and downloads are not available in SmoothCast for {platform} yet"
    if packaged_launcher():
        return ""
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
        peer = _peer_selected(path) and not link_ubuntu_limit.namespace_block()
    reason = unsupported_reason(peer=peer)
    if reason:
        return False, reason
    if program := packaged_launcher():
        try:
            done = subprocess.run([program, "--prepare"], stdin=subprocess.DEVNULL, capture_output=True, timeout=150,
                                  check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"could not prepare the launcher: {type(exc).__name__}"
        return (not done.returncode, program if not done.returncode else
                "could not prepare the launcher: " + done.stderr.decode("utf-8", "replace").strip()[-300:])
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

