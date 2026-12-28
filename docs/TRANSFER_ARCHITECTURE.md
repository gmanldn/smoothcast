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

## 2.8 storage admission and recovery (#5144, #5213, #5224)

Design and acceptance contract (9 December 2026). The ticket/PR and exact-SHA
qualification receipts are authoritative for implementation status; this
section is not a claim of completed cross-platform qualification.

- **Plan before allocating:** direct browser/receiver Range and mesh relay do
  not require a local full-file staging allocation in the pure route planner.
  Progressive ingestion reads a growing staged host file; its initial buffer
  is not its total disk requirement. For a positive measured staging budget,
  require both a known complete source size fitting that budget and a fitting
  startup buffer. Complete upload also needs the full size to fit. Exclude
  infeasible staged routes from the fallback ladder, not just the first
  choice. Zero budget is the existing unmeasured sentinel, not proof of space
  or a reservation. A route decision never authorizes playback or allocation.
- **Forecast conservatively:** the finite-media constant-rate deficit is
  ceil(size_bytes * max(0, bitrate - bottleneck) / bitrate), with both transfer
  legs positively measured. It is a startup lower bound, not proof of
  available verified bytes or variable-bitrate playback continuity.
- **Fail truthfully:** local prepared-media capacity failures reported by
  HTTP 507 remain distinct from media defects. Never publish incomplete
  output or a false completed receipt. A known rendition storage failure may
  retry (automatic or explicit) only when measured free space covers the
  configured maximum job size plus the existing 128 MiB safety floor. Failed
  measurement is not available capacity. Retain the failure marker when
  cache room or worker admission is refused; clear it only on actual worker
  admission. Ordinary media failures retain explicit retry semantics.
- **Preserve ownership and data:** active read leases, original media,
  durable upload receipts, queued items and current/rollback generations
  are protected. Use existing cache ownership and pin rules; no emergency
  deletion of unrelated files, playback command replay, new polling loop or
  receiver activation. The capacity measurement is advisory and may race
  with other writers; the worker's existing preflight and failure boundary
  remain mandatory. This is not a filesystem reservation.
- **Acceptance:** synthetic exact-fit/one-byte-short/unknown-size route tests,
  direct/relay fallback checks, repeated retry under low or unavailable
  capacity, cache/worker refusal after space briefly returns, recovery when
  capacity returns, and ordinary media-failure retry. Broader runtime
  ENOSPC/EDQUOT/read-only, fsync/rename/receipt, restart and concurrent
  playback qualification remains tracked by #5144 and #5056; no physical
  receiver or actual disk exhaustion is required for these focused tests.
