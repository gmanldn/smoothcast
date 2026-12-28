# Room media revocation across mesh peers

This design covers removal of a room-managed upload that may have been pulled
or cached by other SmoothCast nodes. It does not revoke an ordinary shared
library file and never sends or accepts a filesystem path.

## Identity and authority

Identify one shared upload by `(origin_node_id, origin_upload_id, content_key)`.
`origin_upload_id` is the origin's opaque upload handle; `content_key` is the
verified SHA-256. The authenticated mesh RPC sender must equal
`origin_node_id`. A display name, local path, or content key alone is never
authority to remove a peer's data. A peer removes only its room-managed copy
whose persisted source identity matches all three fields. It never removes an
original library path.

## Durable state and delivery

Before unpublishing or deleting source bytes, the origin atomically records a
revocation tombstone and its pending recipient node IDs. The recipient set
comes from durable records of nodes to which a source ticket was issued; a
ticket may have produced a copy even if its completion acknowledgement was
lost. The origin also removes the upload's bearer share token, so later ticket
requests fail immediately.

The origin sends an idempotent, authenticated `revoke` RPC containing the
identity tuple and a fresh request ID. The peer validates the tuple against its
own persisted peer-copy record, writes its local tombstone before replying,
removes the room entry from availability, and schedules deletion of the
room-owned cached bytes. A duplicate request returns the same acknowledgement.
An acknowledgement means the tombstone is durable and the item is no longer
available; it does not claim physical deletion if queue or playback still holds
the file. Existing bounded cleanup retries physical deletion after those pins
release.

Pending origin tombstones are retried when a peer becomes reachable and during
bounded anti-entropy sweeps. They survive restart and remain pending while any
known recipient is offline. The peer retains its tombstone for 30 days after
durable receipt, which exceeds the one-hour transfer lifetime; late transfer
completion must check the tombstone before publishing a copy. This prevents a
delayed response or restart from restoring revoked media.

## Bounds and compatibility

Cap each origin outbox at 1,024 tombstones and 64 recipients per tombstone,
matching the mesh's 64-node ceiling. Do not expire an origin tombstone while it
has pending recipients. If the outbox or recipient list is full, refuse the
removal before deleting source data and report that it can be retried; never
drop an unacknowledged revocation. Peer tombstones are capped at 1,024; while
all retained entries are unexpired, refuse new share pulls rather than evict a
revocation that could allow stale data to return.

Room-media sharing requires the negotiated revocation capability. A peer that
does not support it cannot receive new room-media tickets. This keeps mixed
versions fail-closed while preserving ordinary library browsing and playback.

The implementation must prove two-peer delivery, offline retry after reconnect,
restart persistence, stale-completion refusal, duplicate idempotence, and
deferred deletion while a peer copy is pinned. No real receiver is involved.
