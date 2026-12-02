"""Ratchet: no new hand-rolled ``os.replace`` writers (ARCH-13, #701).

Persistent state goes through ``store.Store`` (atomic, fsynced, owner-only,
schema-versioned). Modules below still hold their own temp+rename code; the
counts only go down. When you migrate one to ``Store``, lower or delete its entry.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ALLOWED = {
    # One-shot launcher receipt is exact ASCII commit data, not a Store record.
    "cast_app_lifecycle.py": 1,
    # Config saves merge per-key edits under the cross-process lock, preserve
    # corrupt/newer-schema files, and fsync the directory after replacement.
    "config_control.py": 1,
    "diagnostics.py": 1,
    # 1 = the prepared-DLNA-cache publish: an atomic media-file move (staging ->
    #     cached MP4), not persistent state, so store.Store framing does not apply (#818).
    "dlna.py": 1,
    # 1 = the HLS cache-directory publish: an atomic directory rename (staging
    #     dir -> cache dir); store.Store writes files, not directory moves (#818).
    "hls_cache_migration.py": 1,
    "house_fetch.py": 1,
    "link_provision.py": 1,
    "mesh_acquisition_store.py": 2,
    "mesh_acquisition_transfer.py": 1,
    "presence.py": 1,  # test_presence pins exact bytes (<120) so Store framing cannot be used
    # 1 = the finished-upload rename (a file move, not state). 1 = the queue-upload
    # checkpoint writer, which needs O_NOFOLLOW, short-write handling, a compact ASCII
    # record the recovery reader parses and directory-fsync ordering that Store lacks (#568).
    "portal_uploads.py": 2,
    # Receiver memory keeps a pre-parse byte cap plus nested digest validation;
    # its semantic quarantine and read-modify-write need a bounded Store hook.
    "receiver_memory.py": 2,
    # 1 = _replace, the one Windows sharing-violation retry that every Store
    # write goes through (#2142); 2 = the quarantine renames in replace_bytes and
    # Store._load, the audited primitive for exact-byte records (#2163).
    "store.py": 3,
    "streamer_generation.py": 1,
    "subtitle_encoding.py": 1,
}


def _counts() -> dict[str, int]:
    return {path.name: path.read_text(encoding="utf-8").count("os.replace(")
            for path in (ROOT / "src").glob("*.py")}


def test_no_new_raw_os_replace_writers():
    worse = {n: (c, ALLOWED.get(n, 0)) for n, c in _counts().items() if c > ALLOWED.get(n, 0)}
    assert not worse, f"use store.Store instead of a new os.replace writer (found, allowed): {worse}"


def test_allowlist_only_shrinks():
    found = _counts()
    fixed = {n: a for n, a in ALLOWED.items() if found.get(n, 0) < a}
    assert not fixed, f"lower or delete these entries; the writers are gone: {fixed}"
