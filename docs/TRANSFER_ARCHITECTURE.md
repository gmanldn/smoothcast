# Browser-to-mesh transfer sessions (#569)

Contract: `src/transfer_session.py` (pure; not yet wired into `portal_uploads`, which stays the live API behind a feature flag until end-to-end tests pass).

| Call | Purpose | Codes |
|---|---|---|
| `POST /api/transfers` | `{intent: add\|play\|queue\|copy, client_op_id, name, size, media_type?, digest?, target?: {node, room}, early_stream?}` | 201 new, 200 duplicate op, 400, 404 unknown target, 409 target offline / op reused, 413, 429, 507 |
| `GET /api/transfers/<id>` | status | 200, 404, 410 expired |
| `HEAD`/status for resume | restart at `durable_bytes` | 200 |
| `PUT /api/transfers/<id>/data` | sequential chunk at `received_bytes` | 200, 409 offset_mismatch, 413, 416 |
| `POST /api/transfers/<id>/finalise` | verify digest, make ready; idempotent | 200, 409, 422 |
| `DELETE /api/transfers/<id>` | cancel | 204, 409 |

Errors: `{"error": code, "message": plain text}`. Other owners' sessions return 404. No path leaves the server.

States: negotiating → transferring → buffering → ready → playing → completed; failed and cancelled are terminal.

Budgets: 32 GiB per file, 64 GiB pending in total, 4 active per browser, 16 active overall, 8 MiB chunks, one chunk at a time, 2 h idle expiry.

Routing: `copy` requires a chosen target; otherwise the least-loaded online peer is chosen. If a target disappears, a non-copy transfer with durable bytes (or none sent) moves to another peer as a `relay` without re-upload; otherwise it fails with `target_lost`.

Guards: LAN-only and Host/Origin checks (`guard`) apply to every route.

## Live upload durability (`portal_uploads`, #568)

- Chunks are sequential, owner-bound and at most `CHUNK_SIZE` (8 MiB); written in 64 KiB blocks. Max 3 active uploads overall.
- `received` is bytes written (volatile); `committed` is the last fsynced offset. A coalesced checkpoint (`CHECKPOINT_BYTES` 16 MiB or `CHECKPOINT_SECONDS` 5 s, whichever first) fsyncs the file, advances `committed` and atomically rewrites the metadata sidecar. Finalise always fsyncs the file and the directory entry.
- Responses expose both `received` and `committed`; clients that only read `received` keep working. Never treat `received` as crash-safe.
- Network retry resumes at `received`. After a process crash recovery truncates the partial to `committed` and resumes there; a partial shorter than `committed` is discarded.
- A failed chunk rolls back to its start offset (no unacknowledged bytes, gaps or overlaps).
- Not yet measured: fsync count, CPU and p95 progress delay on real phones/browsers (acceptance still open); server-side `negotiate_chunk_size(rtt_ms, throughput_bps)` bounds chunks to 1-8 MiB; the browser client does not yet send link hints (default stays 8 MiB).


## Owner-approved P0 transfer contract (5 December 2026; #1244, #570, #3888, #3756)

These are release requirements, not assertions of completed implementation.

1. Version activation must be seamless for uploads: retain identity and resume from the last durable checkpoint, without replaying playback or weakening owner fencing. Until recovery passes fault-injection tests, existing admission gates remain in force.
2. Distinguish received bytes, durably committed bytes, SHA-256 verification, catalogue publication, queue commitment and receiver confirmation. Only verified durable catalogue publication permits a completed-file receipt. Persist owner-bound idempotent receipts across restart; no false queue/cast acknowledgements.
3. Keep incomplete transfers for seven days from last activity. Orderly shutdown is not cancellation; preserve existing checkpoint and partial, truncate volatile bytes on recovery. Verified/published catalogue records are excluded from age-only reaping; explicit storage-policy eviction must respect queue, replica and playback pins. Until quota-aware eviction is qualified, refuse new reservations on low disk space rather than delete verified media.
4. Show compact persistent transfer status on every pane, full details in Queue: actual route, speed (correct units), received/total, durable bytes, ETA, current stage, retries, pause/resume/cancel and retained receipt. Unknown values stay unknown.
5. Resume via another eligible node with the same transfer identity only when authenticated routing and verified prefix are available. Otherwise resume from zero with the original file where possible; browser file access may require re-selection. Never invent continuity, assume a replica, or replay a Cast Now intent without valid authority.

Private runner evidence must cover privacy-safe lifecycle phases and bounded retry/throughput/commit timing, without names, addresses, URLs, tokens or raw paths. Release acceptance requires injected restart/rollback at every durable transition, lost acknowledgements, browser reconnect, disk exhaustion, and mixed-version alternate-node recovery. Local checkpoint preservation alone is not seamless cross-node recovery.
