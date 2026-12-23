# Mesh upload cache: slices 2 and 3 plan (#5547)

Status: design only. Slice 1 (setting, background cache, local Delete,
`src/mesh_upload_cache.py`, `src/mesh_cache_forget.py`) is on develop. Nothing
below is implemented.

## What exists

- Delete calls `mesh_upload_cache.forget(server, key)` from `portal_pool.py`,
  which removes this computer's copies of the content key. A copy still used by
  the queue or playback is remembered and `sweep` removes it later.
- Peers learn what a node holds only through shared-folder replication
  (`library_replication.py`, `/mesh/library/*`) and fetch by key with
  `GET /mesh/file/<key>` (`mesh_files.py`, resolved by `indexer.resolve_path`).
  The mesh cache folder (`MeshLibrary.cache_dir`) is not indexed, so peers
  cannot see or pull cached uploads.
- `mesh_policy.MeshPolicy` authorises any private-LAN caller that is not
  blocked. There is no identity-scoped revocation yet (#5470 design slice).

## Slice 2: propagate Delete to other nodes

Needed: a mesh message "drop cached copy of key K" sent to every peer, plus a
durable, bounded tombstone set for offline peers (applied at next sync).

Design:
1. Tombstone record `{key, deleted_at}` in a small bounded store (cap about 256
   keys, oldest dropped), owned by the node where the Delete happened.
2. Peers apply it on sync by calling `mesh_cache_forget.forget(server, key)`,
   which already respects in-use copies and defers via `sweep`.
3. Wire: a new authenticated call beside `/mesh/library/*`, or a tombstone list
   carried in `/mesh/library/generation`, so offline nodes converge on next poll
   without extra traffic.

Blockers (why not shipped in this slice):
- Authorisation. Any LAN peer may reach protected mesh calls under the default
  policy, so a delete message lets any LAN host remove another node's cache
  entries. It must be limited to the origin that advertised the key, which
  needs the identity-scoped revocation work of #5470 first.
- A tombstone must not delete a copy the user re-uploaded later: the key must
  carry the origin and `deleted_at`, and a newer cached copy wins.
- Owner decision needed on whether a peer's deliberately pulled copy (not an
  upload cache) is also removed.

## Slice 3: advertise cached uploads by content key

Needed: peers can see and pull cached upload copies.

Design: expose the mesh cache folder as a read-only, non-browsable origin
section in the replica index (entries by `content_key` and size only, no
filename, no relative path), and let `MeshFiles.resolve_local` fall back to a
cache-folder lookup by key (`house_fetch.cache_path`) after the indexer.

Blockers:
- Privacy and consent. Room uploads are guest files; advertising them to the
  whole LAN, including titles in search, needs an owner decision. Smallest safe
  choice: advertise key and size only, never title, and serve only to a peer
  that already names the key (it must have seen it in the room or queue).
- `resolve_local` is also the path used by receivers; a cache fallback must
  keep the verified-copy check from `mesh_upload_cache.store` and must not
  serve `.part` files.
- Replica index changes touch the library generation counter; adding cache
  keys must not bump it on every cache write (coalesce, no polling).

## Ordering and tests

1. #5470 identity-scoped revocation (authorisation basis).
2. Slice 3 read path (key-only advertise plus serve), tests: cached key is
   served by `/mesh/file/<key>`; `.part` and unknown keys 404; no title leaks.
3. Slice 2 tombstones, tests: peer removes unused copy, defers an in-use copy,
   a newer re-cached copy survives an older tombstone, offline peer applies it
   at next sync, unauthorised origin is ignored.

No forbidden files (cast_session, streamer, startup_cleanup, dlna) are needed.
