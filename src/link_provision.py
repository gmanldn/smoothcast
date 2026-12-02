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
import tempfile

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "link_sandbox_bwrap.py"


def wrapper_path() -> Path:
    import paths
    return paths.config_dir() / "link-sandbox"


def _wrapper_body() -> str:
    """Bind the wrapper to the current policy, interpreter and sandbox binary."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise FileNotFoundError("bubblewrap is missing")
    binary = Path(bwrap).resolve(strict=True)
    policy = hashlib.sha256()
    for source in (_SCRIPT, _SCRIPT.parent.parent / "src" / "link_egress.py", binary):
        policy.update(str(source).encode("utf-8"))
        policy.update(b"\0")
        policy.update(hashlib.sha256(source.read_bytes()).digest())
    return (f"#!/bin/sh\n# SmoothCast policy {policy.hexdigest()}\n"
            f"exec {shlex.quote(sys.executable)} {shlex.quote(str(_SCRIPT))} \"$@\"\n")


def _matches(path: Path, body: str) -> bool:
    try:
        return (path.is_absolute() and not path.is_symlink() and path.is_file()
                and os.access(path, os.X_OK)
                and path.stat().st_size == len(body.encode("utf-8"))
                and path.read_text(encoding="utf-8") == body)
    except (OSError, UnicodeError):
        return False


def default_launcher() -> str:
    """Return only a current bundled launcher, never a stale generation."""
    if unsupported_reason():
        return ""
    path = wrapper_path()
    try:
        return str(path) if _matches(path, _wrapper_body()) else ""
    except (OSError, UnicodeError):
        return ""


def unsupported_reason() -> str:
    if not sys.platform.startswith("linux"):
        return ("the shipped reference launcher is Linux-only; this platform needs its own "
                "launcher (set SMOOTHCAST_LINK_SANDBOX) that passes 'smoothcast --link-check --qualify'")
    if not shutil.which("bwrap"):
        return "install bubblewrap (package 'bubblewrap'), then run 'smoothcast --link-check --setup'"
    if not _SCRIPT.is_file():
        return "scripts/link_sandbox_bwrap.py is missing from this installation; reinstall SmoothCast"
    return ""


def install() -> tuple[bool, str]:
    """Create or refresh the wrapper. Returns (ok, plain message)."""
    reason = unsupported_reason()
    if reason:
        return False, reason
    path = wrapper_path()
    tmp = None
    try:
        # Preserve the qualification receipt across unchanged room restarts.
        body = _wrapper_body()
        path.parent.mkdir(parents=True, exist_ok=True)
        if _matches(path, body):
            return True, str(path)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent,
                                         prefix=".link-sandbox-", delete=False) as handle:
            tmp = Path(handle.name)
            handle.write(body)
        tmp.chmod(0o700)
        os.replace(tmp, path)
    except (OSError, UnicodeError) as exc:
        return False, f"could not write launcher: {exc}"
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return True, str(path)

