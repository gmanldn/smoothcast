"""Verified source materialisation for focused, offline hosted checks.

The manifest is a trusted connector export pinned to an exact commit. Blob
hashes check bytes, not commit membership or publisher authenticity. This
helper is not a security sandbox, test runner or release qualification gate.
"""
from contextlib import contextmanager
from hashlib import sha1
from pathlib import Path, PurePosixPath
import re
import tempfile

_SHA = re.compile(r"[0-9a-f]{40}")
_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"{prefix}{i}" for prefix in ("COM", "LPT") for i in range(1, 10)}
_MAX_FILE = 8 * 1024 * 1024
_MAX_TOTAL = 64 * 1024 * 1024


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
        for entry in entries:
            name, digest = entry["path"], entry["sha"]
            parts = _parts(name)
            # Reject case-fold collisions on every platform, not only Windows.
            if name.casefold() in seen or not isinstance(digest, str) or not _SHA.fullmatch(digest):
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
