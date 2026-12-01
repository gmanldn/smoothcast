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

## Automatic self-update for installed nodes (Linux)
An **installed** node (not a source checkout) checks `develop` about every 10 minutes through a
systemd user timer (`smoothcast-update.timer`, written by setup; `setup/auto_update.py --install-timer`
to repeat). It never uses the working directory, so a dirty or missing checkout cannot block it.

1. **Check:** `git ls-remote` for the develop tip; offline or unchanged is a silent no-op.
2. **Stage:** a fresh clone at exactly that SHA into `<cache>/staged-develop/<sha12>` (newest 2 kept).
   Trust rule (owner decision 2026-11-28): the exact SHA from the official HTTPS origin; an unsigned
   commit is accepted, a bad or revoked signature is refused. The live install is not written.
3. **Switch** only when all hold: exactly one primary (or none), no recent upload/mesh-transfer files
   (`*.partial`, `.*.upload.tmp` touched within 2 min; unreadable counts as busy), and either no
   playback or a qualified direct/HLS cast. The primary is asked to quit cooperatively, the build is
   installed, SmoothCast relaunches and re-adopts the stream. Otherwise it waits for the next cycle.
4. **Consent:** automatic staging is off unless Preferences saves
   `"auto_update_installed": true` in `config.json`. Missing or unreadable
   settings keep the timer inactive. Preferences shows this control only when
   the installed Linux systemd timer is present; it is unavailable on the `main`
   channel because this timer currently follows `develop`.

The hosted exact-SHA regression wait remains on by default. For a local,
consented `develop` install that should advance on its own checks, set
`{"require_hosted_ci": false}` in `auto_update_policy.json` beside `config.json`.
This skips only the hosted wait: the exact origin SHA, staged source/runtime
health and ancestry checks, transfer/playback safety, and rollback protections
still apply. Missing, malformed or unreadable policy keeps the hosted wait on.

**UNVERIFIED:** no real switch has been run on a live node; Linux/systemd only; the relaunch needs the
timer's session to have display variables. The portal and mesh listener live in the primary, so peers
see this node drop and rejoin during the restart (install time is not yet measured or pre-staged).

## Front-page "Update and restart" on an installed copy (#138)
An installed copy (no `.git`) uses `src/update_installed.py`; it never reads a source checkout.
The button's 10-minute check compares the installed commit with the official develop tip
(`ls-remote`, ~1 s) and stages it at once through a persistent bare cache (first stage ~8 s,
later ones fetch only new commits), so the button appears only when the build is **already
downloaded**. A click writes the restart intent when the cast can survive, starts a detached
`setup/auto_update.py --apply <sha> --wait-pid <gui>`, and quits the GUI. The helper waits for that
exact PID, runs `<stage>/setup/bootstrap.py --target <os> --yes --no-shortcuts --install-dir <install>`
(all three platforms; forward-only: the installed commit must be an ancestor), verifies the installed
revision, then relaunches. A failed install relaunches the previous build. Staging and install run
niced / below-normal so the cast keeps priority. Workers outliving the GUI keep the stream running;
the portal and mesh listener are in the GUI process, so mesh peers drop until it is back.

**UNVERIFIED:** no real click-through; install duration not measured (venv is reused when healthy, so
expected to be file copy plus health probes); macOS/Windows paths are unit-tested with fakes only.

### Activation identity and diagnostics

The updater checks a PID-, boot- and installation-bound first-paint receipt for the
actual loaded commit, never the mutable disk marker. It sends quit to the verified
unique session D-Bus owner and waits for exit before installing. A matching live
receipt is required after relaunch; otherwise activation is reported unverified.
When the disk SHA already matches the candidate, the installer is not repeated.
