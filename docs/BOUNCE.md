# bounce.py: update and restart controls (#626)

Run `python3 bounce.py` from the repo root to move a checkout to the latest build on the
`develop` channel and restart SmoothCast. It is explicit and operator-triggered; ordinary
`sc.py` launches never fetch. The commit SHA is authoritative and no version is bumped.

| Option | Effect |
| --- | --- |
| `--dry-run` | Print the plan and change nothing. |
| `--local` | Use this checkout's HEAD; do not fetch. |
| `--restart` | Restart even when already current (only when playback is safe, see below). |

## What it decides
It fails closed: an unreadable checkout or unknown latest build refuses with nothing changed.

- **Dirty checkout** (local changes to tracked files): refuses. Nothing is overwritten.
- **Diverged checkout** (HEAD is not an ancestor of the target): refuses.
- **Offline or fetch fails**: reports that the update source is unreachable; the running
  SmoothCast is untouched.
- **SmoothCast or a saved playback session is running**: defers with "Update ready; waiting
  for the playback session to finish". Playback is never stopped, killed or restarted.
- **Qualified direct or HLS cast** (workers outlive the primary): the primary is asked to
  quit cooperatively, the new build is verified, controls restart and re-adopt the stream.
  If the primary does not hand off, it and its playback stay untouched.
- **Nothing running**: fast-forwards, verifies the install, starts SmoothCast.

Output is one calm line per step: Checking latest build, Prepared SHA, Preserving playback,
Restarting controls.

## Not yet qualified
DLNA, local playback, portal uploads and mesh transfers are treated as process-owned and are
deferred, never interrupted. Zero-interruption handoff is **UNVERIFIED** on real receivers and
on macOS and Windows; no gap time has been measured. Candidate signature verification
(#579) is not part of this script yet.
