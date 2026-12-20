"""Cheap identities of a stored upload: recognition sample and verified stat (#4014).

Split from ``portal_uploads`` (#5527). Neither is a content digest: a reuse
match is always confirmed against the stored file's full SHA-256 identity.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat

_O_BINARY = getattr(os, "O_BINARY", 0)

# Browser v3 recognition sample (``firstChunkHash``): first, middle and last
# 64 KiB blocks. Not a content digest; a reuse match is confirmed against the
# stored file's verified full SHA-256 identity (#4014).
FINGERPRINT_SAMPLE_BYTES = 64 * 1024
_SAMPLE_FINGERPRINT = re.compile(r"[0-9a-f]{16}\Z")


def sampled_fingerprint(path: Path, size: int) -> str:
    """Python twin of the browser's v3 ``firstChunkHash``; reads at most 192 KiB."""
    mask = 0xFFFFFFFF
    width = min(size, FINGERPRINT_SAMPLE_BYTES)
    offsets = list(dict.fromkeys((0, (size - width) // 2, size - width)))
    a, b = 0x811C9DC5, 0x9E3779B9
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | _O_BINARY)
    with os.fdopen(fd, "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError("fingerprint source must be a regular file")
        for offset in offsets:
            n = offset
            while n > 0:
                byte = n % 256
                a = ((a ^ byte) * 0x01000193) & mask
                b = ((b ^ byte) * 0x85EBCA6B) & mask
                n //= 256
            source.seek(offset)
            block = source.read(width)
            if len(block) != width:
                raise ValueError("stored file is shorter than its recorded size")
            for byte in block:
                a = ((a ^ byte) * 0x01000193) & mask
                b = ((b ^ byte) * 0x85EBCA6B) & mask
    return f"{a:08x}{b:08x}"


def _content_stat(path: Path) -> tuple[int, int, int]:
    """Cheap identity of a stored regular file: size, mtime_ns and inode."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("stored media must be a regular file")
    return (info.st_size, info.st_mtime_ns, info.st_ino)


def _cached_content_stat(value: object, digest: str, path: Path) -> tuple[int, int, int] | None:
    """Trust a persisted SHA-256 identity only while the file's stat still matches."""
    if (not isinstance(value, dict) or value.get("sha256") != digest
            or not isinstance(value.get("stat"), list) or len(value["stat"]) != 3
            or any(type(part) is not int for part in value["stat"])):
        return None
    cached = tuple(value["stat"])
    try:
        return cached if _content_stat(path) == cached else None
    except (OSError, ValueError):
        return None
