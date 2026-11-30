# HLS cache root migration (#701)

`paths.hls_cache_dir()` stays at the historical `~/.cache/cast-control` root
until a migration can run without stranding an in-flight playlist. The target
is `paths.cache_dir()` (XDG-aware on POSIX, `LOCALAPPDATA` on Windows).

## Plan

1. Migrate only at startup, before the HLS server or streamer binds, and only
   when no HLS generation is marked active. A live session keeps the legacy
   root for its whole lifetime.
2. Probe both roots. If the target already holds a migration marker, stop.
   Otherwise build the target beside it and rename the legacy tree when both
   are on one filesystem; across filesystems copy to a temp sibling, fsync
   files and the directory, verify byte sizes and file digests, then rename.
3. Write the marker last, containing schema, source path, completion time and
   the verified digest. Re-running after an interruption resumes from the temp
   sibling; a failed copy leaves the legacy tree intact and usable.
4. Keep the legacy tree until one successful startup and session use the
   target; only then remove it. Never follow symlinks or junctions and keep
   0700/0600 ownership on both platforms.
5. Roll back to the legacy root if the target cannot be created or verified.

## Tests

Temporary directories only; no GTK or receiver. Cover an empty target, an
already-migrated target, a same-device rename, a simulated cross-device copy,
an interrupted copy, a corrupt source, a symlink/junction at either root, and
repeated runs.
