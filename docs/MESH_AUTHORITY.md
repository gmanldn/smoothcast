# SmoothCast 3.0.0 room authority wire contract (#1228)

Canonical architecture: [#1227](https://github.com/gmanldn/smoothcast/issues/1227).
The earlier advisory primary in MESH_DESIGN.md and process-local heartbeat
are discovery/observation, not evidence of room authority.

## Negotiation and boundaries

`mesh.room.authority.v1` is an opt-in capability of the existing
`peer_protocol` handshake, distinct from base mesh records and discovery.
Both sides must explicitly negotiate it; legacy and disabled peers are
discoverable but cannot submit authoritative commands. The pure contract
in `src/mesh_authority.py` does not advertise the capability or register
an RPC. Enable it only when quorum, durable ordering, admission,
authentication and executor fencing are all wired. Heartbeats never
grant write permission.

## Command object (v1)

| Field | Contract |
| --- | --- |
| v | Integer 1 |
| room_id, sender_id, session_id | Stable lower-case 32-hex IDs |
| command_id | Opaque 1–128 ASCII token; reuse unchanged on retry |
| term, config_epoch | Positive exact JSON integer |
| expected_revision, generation | Nonnegative exact JSON integer |
| target_id, action | Opaque 1–128 ASCII token |
| payload | JSON object; action-specific validation remains mandatory |

All counters are at most 2^53−1. Objects are bounded to 8192 encoded
bytes, depth 6 and 256 values. Nonfinite numbers, boolean counters,
non-JSON objects and malformed identities are rejected. Future optional
fields are preserved in the canonical fingerprint but have no implied
execution semantics. Breaking behaviour requires a new negotiated version.
No media bytes, credentials or private file paths belong in this lane.

The transport verifies the peer identity and permission; the coordinator
checks the room, term, voter configuration, expected revision and
target/session generation. The authoritative writer must additionally
prove current quorum/fence and validate action-specific permission and
payload before committing. Browser-originated actions use their existing
authenticated room ingress; a browser is not a voting node.

## Receipts and replay

A receipt includes v, command_id, term, config_epoch, phase, commit_index
(nullable), and a stable opaque reason code. Scope responses to the
authenticated request and room, and never infer physical playback from
a dispatch acknowledgement.

- pending: accepted for consideration, no commit index.
- committed: authoritative durable log index, not receiver success.
- dispatched: committed command sent to its fenced executor.
- confirmed: actual matching outcome observed.
- rejected: admission or execution refused; index if already committed.
- uncertain: committed action with ambiguous external outcome; never blindly retry.

Look up replay by (room, authenticated sender, command ID) in the durable
journal. Identical fingerprints return the stored receipt without side
effects even after leadership changes; altered fingerprints are rejected.
The pure validator accepts an externally supplied prior fingerprint; it
does not own or allocate a replay cache. The durable journal (#1231)
must bound retention via a committed replay watermark or equivalent
fence: an expired ID cannot become a fresh mutation simply because its
receipt was compacted. No unbounded in-memory deduplication and no
silent re-execution on ambiguous outcome.

## Delivery status

Only the pure wire validation contract and focused tests are implemented
by this slice. No production authority switch, election, journal,
transport registration or receiver operation is claimed. See #1229,
#1230, #1231 and #1233 for those dependent slices.
