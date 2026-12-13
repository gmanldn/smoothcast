"""Ratchet: no new hand-rolled ``os.replace`` writers (ARCH-13, #701).

File moves go through store.promote_file; directory renames stay listed with a reason.
Persistent state goes through ``store.Store`` (atomic, fsynced, owner-only,
schema-versioned). Modules below still hold their own temp+rename code; the
counts only go down. When you migrate one to ``Store``, lower or delete its entry.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ALLOWED = {
    # 1 = the HLS cache-directory publish: an atomic directory rename (staging
    #     dir -> cache dir); store.Store/promote_file move files, not directories (#818, #2819).
    "hls_cache_migration.py": 1,
    # 1 = _replace, the one Windows sharing-violation retry that every Store
    # write goes through (#2142); 2 = the quarantine renames in replace_bytes and
    # Store._load, the audited primitive for exact-byte records (#2163).
    "store.py": 3,
    # 1 = the prepared-segment store's atomic publish of one verified binary segment
    #     into its own directory (#5032); not a JSON record, so Store does not apply.
    "portal_local_segments.py": 1,
    # 1 = the frozen-worker snapshot publish: an atomic directory rename (staging
    #     dir of copied modules -> generation dir); a directory move, which
    #     promote_file does not do. Losing the race is harmless (#2819).
    "streamer_generation.py": 1,
}


def _counts() -> dict[str, int]:
    return {path.name: path.read_text(encoding="utf-8").count("os.replace(")
            for path in sorted((ROOT / "src").glob("*.py"))}


def test_no_new_raw_os_replace_writers():
    worse = {n: (c, ALLOWED.get(n, 0)) for n, c in _counts().items() if c > ALLOWED.get(n, 0)}
    assert not worse, f"use store.Store instead of a new os.replace writer (found, allowed): {worse}"


def test_allowlist_only_shrinks():
    found = _counts()
    fixed = {n: a for n, a in ALLOWED.items() if found.get(n, 0) < a}
    assert not fixed, f"lower or delete these entries; the writers are gone: {fixed}"
