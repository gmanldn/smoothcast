# HLS cache root migration (#701)

`paths.hls_cache_dir()` stays at the historical `~/.cache/cast-control` root
until a migration can run without stranding an in-flight playlist. The target
is `paths.cache_dir()` (XDG-aware on POSIX, `LOCALAPPDATA` on Windows).

## Plan

1. Migrate only at startup, before the HLS server or streamer binds, and only
   when no HLS generation is marked active. A live session keeps the legacy
   root for its whole lifetime.
2. Probe both roots. If the target already holds a migration marker, stop.
   Otherwise copy the legacy tree into a temp sibling, fsync files and the
   directory, verify byte sizes and file digests, then rename the temp sibling
   onto the target. Copy-only keeps an active playlist readable at the legacy
   path for the whole compatibility window.
3. Write the marker last, containing schema, source path, completion time,
   digest and file count. Re-running after an interruption discards the
   incomplete temp sibling and retries; a failed copy leaves the legacy tree
   intact and usable. The source is never deleted.
4. Keep the legacy tree until a later retirement slice proves a successful
   startup and session on the target. Never follow symlinks or junctions and
   keep 0700/0600 ownership on both platforms.
5. Roll back to the legacy root if the target cannot be created or verified.

## Tests

Temporary directories only; no GTK or receiver. Cover an empty target, an
already-migrated target, a same-device rename, a simulated cross-device copy,
an interrupted copy, a corrupt source, a symlink/junction at either root, and
repeated runs.

## Independent media workers (#8265, 2.9)

An explicit launch-time `SMOOTHCAST_MEDIA_WORKER` namespace partitions the
historical root under `media-workers/<32 lowercase hex digits>`. It is inherited
by the engine and HLS helper before imports. It does not migrate existing
sessions, confer process ownership, or activate a production worker. Invalid
namespaces fail closed; a scoped source worker must use a frozen HLS server
snapshot, and a listener with absent or different root identity is not
replaceable. Packaged scoped worker launch remains disabled until qualified.

Before production activation, the launcher must hold an exclusive per-target
lease, preserve the namespace across controlled reattachment, isolate helper
cleanup and supervise the independent lifetime. Do not opt in the existing
core or move live media files into the new root. The existing legacy cache
contract remains unchanged for unscoped processes.
