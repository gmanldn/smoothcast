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
import shlex
import shutil
import sys

import store

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "link_sandbox_bwrap.py"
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


def wrapper_path() -> Path:
    import paths
    return paths.config_dir() / "link-sandbox"


def _wrapper_body(*, peer=False) -> str:
    """Bind the wrapper to the current policy, interpreter and sandbox binary."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise FileNotFoundError("bubblewrap is missing")
    binary = Path(bwrap).resolve(strict=True)
    policy = hashlib.sha256()
    sources = [_SCRIPT, _SCRIPT.parent.parent / "src" / "link_egress.py", binary]
    script = _SCRIPT
    if peer:
        script = _SCRIPT.with_name("link_sandbox_peer.py")
        sources.extend([script, Path(sys.executable).resolve(strict=True)])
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
            f"exec {shlex.quote(sys.executable)} {shlex.quote(str(script))} \"$@\"\n")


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
    if not sys.platform.startswith("linux"):
        return ("the shipped reference launcher is Linux-only; this platform needs its own "
                "launcher (set SMOOTHCAST_LINK_SANDBOX) that passes 'smoothcast --link-check --qualify'")
    if not shutil.which("bwrap"):
        return "install bubblewrap (package 'bubblewrap'), then run 'smoothcast --link-check --setup'"
    if not sys.executable:
        return "cannot determine the Python interpreter path for the launcher"
    if not _SCRIPT.is_file():
        return "scripts/link_sandbox_bwrap.py is missing from this installation; reinstall SmoothCast"
    if peer:
        if os.geteuid() == 0:
            return "peer isolation must be set up as the unprivileged SmoothCast owner, not root"
        if not _SCRIPT.with_name("link_sandbox_peer.py").is_file():
            return "peer launcher is missing; reinstall SmoothCast"
        missing = [package for tool, package in _PEER_PACKAGES.items() if not _peer_tool(tool)]
        if missing:
            if not shutil.which("aria2c"):
                missing.append("aria2")  # the next refusal otherwise; ask once
            return ("install " + ", ".join(missing) + " on the SmoothCast computer (Debian or Ubuntu: sudo apt install "
                    + " ".join(missing) + "), then run BitTorrent setup again")
    return ""


def install(*, peer=None) -> tuple[bool, str]:
    """Create or refresh the wrapper, preserving the explicit peer selection."""
    path = wrapper_path()
    peer = _peer_selected(path) if peer is None else peer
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

