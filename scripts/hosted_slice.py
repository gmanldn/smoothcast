"""Verified source materialisation for focused, offline hosted checks.

The manifest is a trusted connector export pinned to an exact commit. Blob
hashes check bytes, not commit membership or publisher authenticity. This
helper is not a security sandbox, test runner or release qualification gate.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha1
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile

_SHA = re.compile(r"[0-9a-f]{40}")
_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"{prefix}{i}" for prefix in ("COM", "LPT") for i in range(1, 10)}
_MAX_FILE = 8 * 1024 * 1024
_MAX_TOTAL = 64 * 1024 * 1024
MAX_OUTPUT_BYTES = 64 * 1024
DEFAULT_TIMEOUT_S = 300.0


def blob_sha(data: bytes) -> str:
    """Git SHA-1 blob identity, not a cryptographic trust assertion."""
    return sha1(f"blob {len(data)}\0".encode("ascii") + data, usedforsecurity=False).hexdigest()


def _parts(name):
    if not isinstance(name, str):
        raise ValueError("invalid source path")
    parts = name.split("/")
    if any(not _PART.fullmatch(p) or p.endswith(".")
           or p.split(".", 1)[0].upper() in _RESERVED for p in parts):
        raise ValueError("invalid source path")
    if PurePosixPath(name).as_posix() != name:
        raise ValueError("noncanonical source path")
    return parts


def _identity(manifest: object) -> tuple[str, tuple[tuple[str, str], ...]]:
    """The source identity a verified tree and its evidence must both carry."""
    if not isinstance(manifest, dict) or not _SHA.fullmatch(str(manifest.get("commit", ""))):
        raise ValueError("full commit SHA required")
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        raise ValueError("nonempty file manifest required")
    files: list[tuple[str, str]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("invalid file manifest entry")
        name, digest = entry.get("path"), entry.get("sha")
        _parts(name)
        if not isinstance(digest, str) or not _SHA.fullmatch(digest):
            raise ValueError("invalid blob SHA")
        files.append((name, digest))
    return str(manifest["commit"]), tuple(files)


@contextmanager
def materialise(export_root: Path, manifest: dict):
    """Yield a fresh verified tree; remove it on success or failure.

    The export must not be concurrently modified. Only listed files are copied;
    missing imports remain errors unless explicitly supplied by the caller.
    """
    if not _SHA.fullmatch(str(manifest.get("commit", ""))):
        raise ValueError("full commit SHA required")
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        raise ValueError("nonempty file manifest required")
    root = Path(export_root).resolve(strict=True)
    seen, spellings, total = set(), {}, 0
    with tempfile.TemporaryDirectory(prefix="sc-hosted-slice-") as scratch:
        tree = Path(scratch)
        for name, digest in _identity(manifest)[1]:
            parts = _parts(name)
            # Reject case-fold collisions on every platform, not only Windows.
            if name.casefold() in seen:
                raise ValueError("duplicate path or invalid blob SHA")
            seen.add(name.casefold())
            for i in range(1, len(parts) + 1):
                prefix = "/".join(parts[:i])
                if spellings.setdefault(prefix.casefold(), prefix) != prefix:
                    raise ValueError("case-conflicting source path")
            source = root
            for part in parts:
                source = source / part
                if source.is_symlink():
                    raise ValueError("symlink in source export")
            if not source.is_file():
                raise ValueError("missing source blob")
            with source.open("rb") as handle:
                data = handle.read(_MAX_FILE + 1)
            total += len(data)
            if len(data) > _MAX_FILE or total > _MAX_TOTAL:
                raise ValueError("source slice exceeds size budget")
            if blob_sha(data) != digest:
                raise ValueError("source blob hash mismatch")
            dest = tree.joinpath(*parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as handle:
                handle.write(data)
        yield tree


# ---------------------------------------------------------------------------
# One explicitly selected offline command, with its evidence recorded


LIMITATIONS = (
    "the selected command runs with this process's privileges: no sandbox, "
    "network isolation or privilege separation",
    "blob hashes prove the exported bytes, not commit membership or publisher authenticity",
    "the child inherits only PATH from this process plus explicitly supplied entries",
    "captured stdout and stderr are truncated to the first 65536 bytes",
    "a timed-out child is killed without its process group, so descendants may survive",
    "this is focused local evidence, never release qualification",
)


@dataclass(frozen=True)
class Evidence:
    """What one offline check ran, on which verified bytes, and with what outcome."""

    commit: str
    files: tuple[tuple[str, str], ...]
    argv: tuple[str, ...]
    exit_code: int | None          # None when a timeout killed it without a status
    timed_out: bool
    stdout: str
    stderr: str
    missing_dependencies: tuple[str, ...]
    limitations: tuple[str, ...] = LIMITATIONS


def _checked_argv(argv: object) -> tuple[str, ...]:
    if isinstance(argv, (str, bytes)) or not isinstance(argv, (list, tuple)) or not argv:
        raise ValueError("an explicit command with at least one argument is required")
    if not all(isinstance(part, str) and part and "\0" not in part for part in argv):
        raise ValueError("invalid command argument")
    return tuple(argv)


def _program(name: str) -> str:
    """The executable to run: an explicit path, or a declared program on PATH."""
    found = name if os.sep in name or (os.altsep and os.altsep in name) else shutil.which(name)
    if not found or not os.path.isfile(found) or not os.access(found, os.X_OK):
        raise ValueError(f"command not found: {name}")
    return found


def _timeout(value: object) -> float:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value <= 0):
        raise ValueError("a finite positive timeout in seconds is required")
    return float(value)


def _dependencies(names: object) -> tuple[str, ...]:
    if names is None:
        return ()
    if isinstance(names, (str, bytes)) or not isinstance(names, (list, tuple)):
        raise ValueError("declare dependencies as a list of program names")
    if not all(isinstance(name, str) and name and "\0" not in name for name in names):
        raise ValueError("invalid dependency name")
    return tuple(names)


def _environment(extra: object) -> dict[str, str]:
    """Only PATH plus what the caller declares; unrelated host values stay out."""
    if extra is not None and not isinstance(extra, dict):
        raise ValueError("environment entries must be a mapping of names to values")
    child = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"}
    for key, value in (extra or {}).items():
        if (not isinstance(key, str) or not key or "=" in key or "\0" in key
                or not isinstance(value, str) or "\0" in value):
            raise ValueError("invalid environment entry")
        child[key] = value
    return child


def _captured(path: Path) -> str:
    with path.open("rb") as handle:
        return handle.read(MAX_OUTPUT_BYTES).decode("utf-8", "replace")


def run(tree, manifest: dict, argv, *, timeout: float = DEFAULT_TIMEOUT_S,
        dependencies: object = (), env: object = None) -> Evidence:
    """Run one explicitly selected command inside a verified tree, and record it.

    *argv* is executed directly without a shell, so shell syntax stays inert.
    The returned record carries the source commit, blob hashes, the command,
    the exit status, bounded output and the acknowledged limits of this helper.
    """
    commit, files = _identity(manifest)
    command = _checked_argv(argv)
    program = _program(command[0])
    limit = _timeout(timeout)
    child_env = _environment(env)
    declared = _dependencies(dependencies)
    try:
        root = Path(tree).resolve(strict=True)
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError("an existing verified tree is required") from exc
    if not root.is_dir():
        raise ValueError("an existing verified tree is required")
    missing = tuple(name for name in declared if shutil.which(name) is None)
    with tempfile.TemporaryDirectory(prefix="sc-hosted-run-") as scratch:
        out, err = Path(scratch) / "stdout", Path(scratch) / "stderr"
        timed_out, code = False, None
        with out.open("wb") as out_handle, err.open("wb") as err_handle:
            try:
                done = subprocess.run([program, *command[1:]], cwd=root, env=child_env,
                                      stdin=subprocess.DEVNULL, stdout=out_handle,
                                      stderr=err_handle, timeout=limit, check=False)
                code = done.returncode
            except subprocess.TimeoutExpired as expired:
                timed_out = True
                killed = getattr(expired, "returncode", None)
                code = killed if isinstance(killed, int) else None
        return Evidence(commit, files, command, code, timed_out,
                        _captured(out), _captured(err), missing)
