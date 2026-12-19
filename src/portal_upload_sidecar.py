"""Sidecar identity and compare-and-discard for upload recovery (#4118)."""
from __future__ import annotations

import os
from pathlib import Path
import secrets


def sidecar_identity(info: os.stat_result) -> tuple[int, int, int]:
    return (info.st_ino, info.st_mtime_ns, info.st_size)


def discard_examined_sidecar(meta_path: Path, examined: tuple | None) -> None:
    """Drop a sidecar only if it is still the file recovery judged (#4118).

    A peer manager may atomically replace the sidecar after it was read.
    Claim it by rename (atomic), compare identity, and put a newer one back.
    """
    claim = meta_path.with_name(f".{meta_path.name}.claim-{secrets.token_hex(8)}")
    try:
        os.rename(meta_path, claim)
    except OSError:
        return  # already gone, or not claimable; the TTL sweep owns it
    try:
        if examined is None or sidecar_identity(claim.lstat()) != examined:
            try:
                os.link(claim, meta_path)  # fails if an even newer one exists
            except OSError:
                pass
    except OSError:
        pass
    finally:
        try:
            claim.unlink(missing_ok=True)
        except OSError:
            pass
