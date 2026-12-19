"""Cache-first resolution of a house item before any peer transfer (#1244, #414).

``cached_copy`` answers "is a verified copy of this content key already in
this computer's house cache?". It reuses ``house_fetch.cached``: the copy is
re-hashed against its key, a corrupt or stale file is removed (and resolution
falls through to the next source) and a hit refreshes the LRU timestamp. A hit
needs no network, no peer, and no copy - the peer may be asleep.

Resolution order for queue/cast requests: shared library on this computer,
then this cache, then a mesh peer copy (``MeshLibrary.fetch_remote`` already
fails over between peers), and only then the item is reported unavailable.
"""
from __future__ import annotations

from pathlib import Path

import fingerprint

FROM_CACHE = "from pnode cache"


def cached_copy(mesh: object, key: object) -> Path | None:
    """The verified cached file for ``key`` or None; never raises for a bad copy."""
    valid = fingerprint.valid_key(key)
    directory = getattr(mesh, "cache_dir", None)
    if valid is None or directory is None:
        return None
    try:
        candidates = sorted(Path(directory).glob(valid[3:] + ".*"))
    except OSError:
        return None
    for candidate in candidates:
        if candidate.name.endswith(".part"):
            continue
        # Import the network-capable fetch module only for a real cache candidate.
        import house_fetch
        try:
            found = house_fetch.cached(Path(directory), valid, candidate.suffix)
        except (OSError, house_fetch.FetchError):
            continue
        if found is not None:
            return found
    return None
