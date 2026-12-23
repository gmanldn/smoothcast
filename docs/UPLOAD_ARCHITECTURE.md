# Browser upload transfer architecture (#568)

Source of truth: `src/portal_uploads.py` (`UploadManager`). Tests:
`tests/test_portal_upload_durability.py`, `tests/test_portal_uploads.py`, and
`tests/test_portal_upload_faults.py`.

## Contract

- **Sequential, owner-bound uploads.** One writer per file; chunks must start at
  the current `received` offset. Gaps and overlaps are rejected. At most
  `MAX_ACTIVE_UPLOADS` (3) run at once; disk quota and `MIN_FREE_BYTES` apply.
- **Chunks.** The server advertises `chunk_size` (`CHUNK_SIZE`, 8 MiB). A request
  is read in `READ_SIZE` (64 KiB) blocks so RAM stays bounded and the interactive control path
  is never blocked by the byte-copy loop.
- **Two offsets.** `received` counts bytes written to the file; `committed`
  counts bytes made durable by `fsync`. Both are reported in status responses.
  Clients that only read `received` keep working unchanged.
- **Coalesced checkpoint.** At the end of an accepted chunk, `fsync` runs
  once the unsynced prefix reaches 16 MiB or 5 s have elapsed since the last
  checkpoint. Finalization syncs any remaining unsynced bytes. A successful
  final rename is followed by a directory sync on Linux before finalization
  returns. A progressive cast can retain the original path.
- **Retry and rollback.** Short or disconnected chunks are truncated back to
  their starting offset for retry. If checkpoint sync fails after a full write,
  the file and received, committed and checkpoint offsets roll back together,
  so the client can retry the same range. A lost acknowledged prefix is
  rejected to avoid zero-filled data.
- **Resume.** While the host process is running, the browser can resume at
  `received`. Queue-only uploads also persist an owner digest, safe file
  identity and committed offset in a private atomic sidecar at each durable
  checkpoint. The upload manager can recover only those queue-only transfers
  when the caller still presents the same owner key; any uncommitted tail is
  truncated to the last fsynced offset. Portal login/session keys remain
  in-memory, so browser resume after a full process restart and reauthentication
  is not yet wired end to end. Play-now uploads are not restored because their
  progressive cast may still own the partial file. Torn, expired or inconsistent
  sidecars never authorize a path or offset and are discarded.
- **Chunk sizing.** The server advertises its 8 MiB maximum in create and
  status responses. The browser starts conservatively at up to 1 MiB, then
  adjusts subsequent chunks from each response time toward a 750 ms request,
  bounded between 256 KiB and the server maximum. Where available,
  `navigator.deviceMemory` caps the chunk size; browsers without that hint use
  the conservative default. This improves adaptation without changing the
  sequential byte-range contract. Authenticated owner rebind after a full
  portal process restart remains open in #568.
- **Progressive input.** When the early-cast policy accepts a growing upload,
  FFmpeg reads it through the private loopback Range server instead of opening
  the partial path directly. Reads wait on the upload watermark, so a paused
  producer does not look like end of file. The loopback URL is released when
  its casting session stops; the completed-file, probe and subtitle paths stay
  local and unchanged. Receiver confirmation remains the boundary for reporting
  playback as started.

## Owner-directed durability and Smart Upload (9 December 2026)

The current transfer contract is not full distributed recovery proof. #1244 and #3968 require stable owner-bound transfer identity, automatic resume across restart/upgrade and eligible node failover, seven-day incomplete retention, checksum verification, durable storage and catalogue registration before completion. Show received versus durable bytes, rate, ETA, phase, route and actionable recovery. Test interruption, lost acknowledgement, corruption, disk-full, revocation and duplicate completion. #4930 adds the planned prominent Media Smart Upload workflow: identify, deduplicate verified bytes, harvest permitted international metadata/art and register in the authorised mesh store; no implicit playback or queue entry. Unknown metadata must not prevent safe storage. These are acceptance requirements, not a claim of end-to-end implementation.

## 100 MiB RAM-backed comparison (27 Nov 2026)

Five runs per policy on Linux tmpfs (`/dev/shm`), with order alternated.
Both policies used the same `UploadManager.append` and `finalize` code,
8 MiB chunks, in-memory input, and real counted `os.fsync` calls.
The per-chunk comparison set the checkpoint threshold to one byte. The
coalesced runs used the default 16 MiB / 5 s thresholds. The benchmark
disabled early cast, made no receiver request and verified the final SHA-256
in each run. Transfer timing includes finalization and excludes the digest
check. The table reports medians across runs, including the median of each
run's nearest-rank p95 append time.

| Policy | MiB/s | Process CPU (ms) | fsync calls | p95 append (ms) |
| --- | ---: | ---: | ---: | ---: |
| Per chunk | 974.20 | 96.63 | 14 | 11.48 |
| Coalesced | 744.92 | 99.65 | 8 | 17.06 |

Coalescing saved six sync calls per transfer. The RAM-backed runs showed
lower throughput and higher append latency for coalescing. Disk-backed
throughput and browser/LAN performance remain unmeasured.
