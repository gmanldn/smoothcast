# SmoothCast release updates and single-instance lifecycle

**Current status, 9 December 2026:** the canonical runtime is the windowless daemon; no GTK fallback. Installed updates consume verified official `develop`, independent of hosted test promotion (#3829). Staging, identity, forward ancestry, integrity, owner consent, health, rollback and playback/transfer admission remain mandatory. Managed generations preserve exact loaded identity. A real host report in #3756 records two automatic managed activations from 2.6.819 to 2.6.820 and 2.6.821; that is not proof of uninterrupted playback or every platform's updater. Native and cross-generation continuity acceptance remains open (#579, #4377). Do not advertise universal zero downtime.

The detailed sections below preserve dated implementation history and owner contracts. References to an active GTK host, historical setup limitations or a pre-cutover target are historical; current behaviour is governed by headless source, [Mesh2 lifecycle](MESH2_LIFECYCLE.md) and newer owner rulings.

## Installed runtime updates from the web, never from a checkout (#1695)

**Current (verified against code, 3 December 2026).**

- An installed copy resolves, downloads and qualifies its own candidate from the
  official remote (`github.com/gmanldn/smoothcast`, `develop`). The development
  checkout (for example `~/Repos/smoothcast`) is never an update source.
- `sc.py` calls `setup/installed_update.py:refresh()`, which runs
  `<install>/setup/auto_update.py --run --installed <install>` with the install's
  own venv Python. `_installed_env` drops `PYTHONPATH`, `PYTHONHOME`,
  `VIRTUAL_ENV`, every `GIT_*` variable, `SMOOTHCAST_LAUNCH_SOURCE`, handoff and
  activation markers and the announced develop tip, so launching from a checkout
  cannot change the candidate or the outcome. `sc.py` may still record the
  checkout path as a launch hint; `refresh()` pops it before the updater runs.
- Fail safe: if the installed updater is missing, is a symlink, has no venv
  Python, or exits non-zero, `_keep_current` prints the reason and keeps the
  running build. It does not fall back to the checkout.
- `refresh()` only acts on Linux (`target == "linux"` and `/proc`) and returns
  without updating when a SmoothCast GUI is already running.

**Staging flow (owner ruling #3829, 5 December 2026).** `auto_update.latest_tip`
selects the exact official remote develop tip, independently of hosted CI and
test promotion;
`auto_update.stage_installed` stages it under
`paths.cache_dir()/staged-develop/<sha12>`, preferring the pinned HTTPS archive
(`managed_fetch.fetch_stage`: no `git` needed) and cloning only as a fallback
(`stage_candidate`, which keeps a bare `.cache.git` of develop in the same
directory). The stage is re-verified before reuse (`_verify_stage`), a bad
signature is refused (unsigned is accepted under the 28 November owner rule),
and `staged.json` beside it records the verdict, restart scope and candidate
identity. `decide_flip` then returns `none`, `wait` or `start`; install happens
through the managed-generation path described below.

**Moving tip (#4081, for owner review of #3829/#3877).** The persistent
supervisor (`activate_service_stage`) activates the prepared, verified stage when
the official remote develop tip equals it *or the stage is still an ancestor of
that tip* (`official_ancestor`, proven against a fresh fetch of official develop;
unknown, offline, rewritten or non-ancestor answers refuse). Demanding the exact
latest tip chased a tip that advances faster than prepare plus the restart
window; the next cycle now follows the newer tip. Every other guard (uptime,
idle/cast admission, retry blocking, receipt verification) is unchanged. Every
refusal logs a stable `reason=` code once per minute, and the daemon exposes its
last bounce refusal as `bounce_blocked` in the update status.

**Target (not shipped; do not describe as working).** Windows and macOS
activation (the installed refresh path is Linux-gated today), a full
two-consecutive-update native run on each platform, and the open staging
failures tracked in #580, #2368, #2417 and #2442 (stale "New generation could
not be prepared"). Those tickets, not this page, decide when staging is fixed;
the failure cause has not been verified here.

**Historical owner decisions on GTK retirement (3 December 2026; cutover subsequently implemented).**
The end state is a headless daemon as the default launch path and the web UI as
the only UI. MPRIS is ported to the daemon. The tray, notifications, global
shortcuts and desktop drag-drop are dropped. There is no `--gtk` opt-in and no
automatic fallback to GTK. The ordered plan is `docs/GTK_RETIREMENT.md` (#2007);
where it still mentions a `--gtk` opt-in or a soak release, this ruling
supersedes it. #2862 is a temporary stopgap, not the end state. Until cut-over,
the update text on this page that mentions the GTK window ("running GUI",
"first-paint acknowledgement") describes the current GTK host.

## Owner ruling: non-disruptive activation and orange update control (5 December 2026, #3877)

This supersedes the blanket prohibition on automatic service bounces below
**only** when the exact candidate can be applied without affecting casting,
ongoing transfers, room authority or visible WebUI continuity. No permission
to interrupt playback, flash a join page, reload a healthy browser, or
weaken existing update consent, transaction, identity and rollback fences.

- Every integrated ticket retains its canonical source-bound PATCH. The
  user wants new versions as frequently as every 30 seconds when real work
  ships; never manufacture version increments on a timer.
- Discover current-build updates on a nominal 30-second WebUI recheck.
  Coalesce concurrent polls, retain error backoff and preserve a verified
  ready candidate rather than making the orange control flicker. Transfer,
  verification, scheduling and integration can take longer than 30 seconds.
- Keep the orange-control contract in #3021: checking, available but not
  downloaded, downloading, verified ready (orange), applying, restart needed
  (orange), current, and actionable failure. Orange means a verified actionable
  candidate, not merely an upstream version or staged bytes.
- A verified non-disruptive candidate may activate automatically about
  30 seconds after becoming ready, or immediately on an authorised click.
  Restart only the affected services, and only under proven dependency and
  ownership isolation. Keep the active cast, transfer, session, current pane
  and healthy page intact. Do not open another browser or present a splash
  for a no-restart apply. Display the actually acknowledged applied identity
  in place while retaining the loaded-process SHA for diagnostics.
- Unknown or disruptive scope stays staged with the orange manual Update
  action, subject to existing playback and transaction fences. Do not infer
  that an idle cast proves a seamless WebUI bounce. Any older automatic
  restart timeout cannot override these requirements.

**Implementation boundary:** this slice changes the current-build WebUI
check cadence only. The pure restart classifier and `decide_flip` settle
contract exist, but the current `run_once` does not pass a verified restart
scope into the gate or execute a settle action. The installed WebUI runner
does not expose a qualified non-disruptive apply path. Wire and verify these
before promising 30-second silent activation. Independent worker/service
bounce, exact-SHA acknowledgement and flicker-free browser acceptance remain
open under #3877, #3021 and #1245. Do not relabel the running build merely
because an update was discovered.

## Owner decision: automatic restarts are grouped (January 2027, #10845)

An automatic update restart happens at most once every 30 minutes and installs the newest
version. This replaces "about 30 seconds after becoming ready" above for updates that restart
SmoothCast. Looking for updates, downloading and preparing them, and updates that need no
restart are unchanged. So are the fences for playback, transfers and open pages.

- **No wait for a person.** A press on the update button, also one made during a cast, restarts
  as soon as the other fences allow, and does not move the 30 minutes.
- **What is counted.** The bounce receipt (`service-bounce.json`) keeps when the last automatic
  restart was claimed and from which build, so the time survives every restart. It counts only
  when a different build runs now: an update that was refused or rolled back delays nothing.
- **Never stuck.** A missing or damaged record, a time in the future (a clock that jumped) and a
  repair of the already selected build do not wait.
- While it waits, the status says `bounce_blocked: grouped`, and the host's button says "Restart
  now". An open page's hour (#9009) runs at the same time, not afterwards.

This lives in `auto_update.automatic_install_waits` and `PersistentStageRunner`. The timer of an
installation without the boot service never restarts a running SmoothCast, so it has no wait.

## Owner clarification: automatically rolling independent services (5 December 2026, #3985)

This is the target contract and supersedes manual-confirmation wording for
ordinary qualified service updates. It does not grant permission to interrupt
a cast, or imply the present monolithic daemon has been split.

- The casting microservice owns the receiver session, stream endpoint,
  encoder lifecycle and source clock. Keep this boundary small and stable;
  no WebUI, discovery, indexing, update fetching or telemetry aggregation in
  its restart dependency closure. A changed casting generation waits for
  positively fenced idle (no active, paused, buffering or loading cast).
  No buffer size or manual confirmation converts active casting into idle.
- Stage and validate updates automatically. Select only changed services from
  a verified dependency manifest; unchanged processes must not bounce.
  Each service must have a proven independent lifecycle and mixed-generation
  protocol/storage compatibility. Unknown scope is not restart authority.
- Independently replaceable control and background services may advance while
  casting continues; preserve room authority, browser authentication, pane,
  controls, transfer state and the media session. Keep the existing browser
  loaded, reconnect transport without visual reset, acknowledge actual
  per-service loaded identities. Show an aggregate applied version only when
  the relevant generation is actually committed; expose pending cast updates.
- Where a control-plane handoff depends on buffering, use freshly measured
  contiguous playable wall-clock seconds, minus measurement age, strictly
  exceeding measured restart/reconnect/rollback budget plus margin. The pure
  planner uses a conservative initial maximum age of two seconds. Unknown
  evidence defers that handoff; it does not stop the media plane.
- Give media work scheduling and I/O precedence over staging and maintenance,
  without unbounded real-time priority. Pin the active media generation and
  protect its endpoint, process birth identity and receiver ownership until
  playback ends. Roll back only the failed service; never issue STOP/LOAD
  merely to update.

**Owner reconfirmation (5 December 2026, #4377):** automatic buffer-protected
activation is required, not merely manual activation or idle-only control-plane
updates. Demonstrated continuity is the admission criterion; buffering is
measured, not inferred. Unknown, stale or insufficient evidence defers the
affected service without interrupting playback or uploads. This ruling does
not authorise bouncing the active casting owner, bypassing consent, reloading
the healthy browser or reporting a newer build before exact acknowledgement.

The casting owner participates in a cooperative handshake: PREPARE names
the exact candidate, affected service and unique operation reservation;
the worker continues serving and grows a bounded playable buffer. READY
acknowledges the same operation, worker instance and media epoch, with fresh
monotonic sample and expiry covering the complete handoff/rollback budget.
Seek, LOAD, ownership change or worker replacement invalidates the epoch.
The owner must consume the reservation once and revalidate immediately before
the bounce; on timeout or insufficient buffer abort preparation and keep
playback running. Reattach and acknowledge the new service without STOP/LOAD.
`admit_prepared_service` validates the receipt, not the IPC authentication,
reservation or actual worker buffering. Those remain execution requirements.

Implementation status: `src/upgrade_plan.py:admit_service_step` is the pure
admission contract for one exact candidate and affected service. Its inputs
must be produced by the real supervisor and revalidated under an owner-fenced
reservation before any process operation. It does not perform restarts.
`#3994` addresses equivalent-build settlement; `#626`, `#1245` and `#1235`
remain execution and resource-priority work. Do not advertise partial rolling
activation until process-isolation and synthetic playback continuity tests pass.

## Who restarts a running GUI (owner ruling, 3 December 2026, #1973/#2438)

The automatic cycle never bounces a running GUI. It checks, stages and
qualifies as before, and installs directly only when no SmoothCast is running.
With SmoothCast open, `decide_flip` returns `wait` ("press Update") and the
staged build waits for the user's Update press, which uses the manual
`UpdateRunner.apply` path (including its playback-preserving bounce). Services
inside the process restart themselves; that does not load changed code, so a
code update takes effect at that user-initiated restart (or the next launch).

## Persistent pnode installation and service-owned updates (#3788)

**Owner ruling, 5 December 2026; required target, not yet shipped.** Every
native installer must offer explicit opt-in to an unattended, boot-start,
self-updating node. Ordinary installation is the default. The installer must
explain continued LAN availability, background resource use, automatic
locally verified develop updates, safe restart behaviour and the means to disable/uninstall.
Never silently opt in during upgrade or noninteractive installation. Preserve
the existing explicit choice on upgrade and make unsupported functionality
clear rather than offering a nonfunctional checkbox.

Platform service ownership must use native facilities: Linux systemd user
service with verified linger; macOS launchd with an appropriate least-privilege
identity; Windows service manager or equivalent boot task with the same
installation identity. Login-only startup does not satisfy boot-before-login.
The supervisor must select a verified managed generation, expose truthful
readiness, never open a browser, and refuse a second owner. Do not promise
native boot parity until verified on each platform.

The existing Linux boot service (#3728) deliberately fences installation
updates while registered, including during restart gaps. Keep that safety
interlock until the service-owned update transaction replaces it:

1. Discover and stage the exact official candidate without mutating live code.
2. Verify the exact official develop SHA, local stage integrity and runtime health.
3. Reserve idle ownership atomically, including pending LOADs, receiver
   transitions and transfers. Active work defers restart; no silent interruption.
4. Under a durable service-owned activation transaction, stop the old owner,
   select the verified immutable generation and restart through the supervisor,
   not through a competing detached launcher.
5. Confirm the new exact running SHA and usable endpoint before committing
   success. On failure, restore the verified previous generation and restart
   under the same supervisor. Bound retries and expose actionable diagnostics.

Only one installation transaction and one primary may exist at a time.
The WebUI reports the real running/staged/qualified/activating/rollback state.
Manual update actions must use the same service authority, not bypass its
maintenance fence. Persistent-node updates must not depend on an open browser,
a desktop login or a local development checkout. Native acceptance requires
two consecutive updates, failed-candidate rollback, reboot before login,
live-playback deferral, explicit decline, upgrade consent preservation and
disable/uninstall on each supported platform. Routine tests use fake managers,
isolated roots and no real service registration.

## Separate deployment and release qualification (P0, 5 December 2026, #3829)

Installed updates follow the official develop tip. No lookup of test, no
fallback to an older green candidate, and no hosted Actions verdict can delay
activation. Explicit automatic-update consent still applies. The installed
runner and detached apply helper repeat local health and exact staged revision
and forward ancestry checks; failure preserves the current generation. Keep
the playback/transfer fences, atomic activation, exact new-build acknowledgement
and rollback. The staged marker is advisory, never authority to activate.
Older managed updater generations must not regain control of the timer unless
they implement this policy. Older already-installed clients may require the
official installer to migrate.

Full three-OS hosted regression qualification continues independently to
advance test for owner-reviewed main integration. Its evidence remains
mandatory for release acceptance, not a dependency of installed develop
updates. Native package and service parity remain unverified.

## Non-negotiable contracts

1. **Running ≠ installed ≠ downloaded ≠ available.** `src/version.py` reports the version imported by the running process. A file changed on disk does not replace loaded Python/GTK DLLs, and an upstream release check is never an installation. **Amendment (owner decision 2b, #1973/#1976):** `version.RUNNING_*` and `running_label()` remain frozen to the loaded code. After a silent no-restart apply, whose manifest diff proves the loaded code byte-identical (restart scope `none`; non-loaded allowlist `docs/`, `tests/`, `.github/`, `.kilo/`, `scripts/ci/`, `packaging/`, root `*.md`, `LICENSE`, `.dockerignore`, `data/parity.yml`, `data/mesh_basics.yml`; computed-from-diff stays authoritative), the *displayed* label may advance to the applied commit. That identity comes only from a distinct source, `applied_identity.displayed_revision()`/`displayed_label()`, which reads the `applied-build.json` receipt written by the updater (`applied_identity.record`). The receipt is bound to the process pid, boot-scoped birth and installation root, so a restarted process shows what it loaded. There is never in-process hot reload.
2. **No silent Internet use.** Startup checks require the new explicit `check_release_updates=true` preference (off by default); the legacy persisted `auto_update` key is ignored. Signature checks use the new `release_check_verify=true` preference (on by default); legacy `verify_updates=false` is ignored. Preferences toggles apply on the next launch.
3. **Never hot-mutate the active generation.** No background `git pull`, `git merge`, `pip install`, MSI overwrite or automatic restart from GTK. Source updates use only checked metadata while the app runs. (Historical S0 contract: the installed web-sourced updater of #1695 above supersedes the checkout-based discovery described in items 2 and 4 for installed copies.) Already-playing media must continue without interruption.
4. **Immutable target.** The updater pins a candidate SHA from `refs/remotes/origin/main` or the corresponding `master` ref, not `FETCH_HEAD` after tag retrieval. It enforces fast-forward ancestry, a strictly increasing semantic release parsed without execution, bounded blob size and, by default, a signature verified with an explicitly trusted key. Frozen apps must never source-update; installed copies update only through the web-sourced managed path above.
5. **One primary per user.** GTK GApplication performs normal session-bus activation. A failed activation does NOT authorise termination by a stale PID or a competing primary. Treat stale/unreachable primary as a recoverable user-visible error, not as proof of ownership. A secondary launch should check before dependency/bootstrap work. Forward media args to the existing primary when healthy.
6. **Privacy and rollback.** Settings, queues, history, user credentials and receiver identity live outside versioned program directories. Never upload them. The old verified program generation remains available until a replacement completes its health checks. A failed attempt leaves previous executable and user data intact.



### P0 offline generation staging (#580, first slice)

`setup/managed_generations.py:stage_local_snapshot` is an **offline primitive**.
Given a caller-authenticated manifest of relative paths, SHA-256 digests and
byte sizes plus an immutable commit ID, it writes a private new generation
under `releases/<commit>`. It enforces bounded file/total sizes, checks every
file digest, rejects symlinks, path escapes, special files and portable-case
collisions, and fsyncs content before publishing the final directory name.
A failed validation or disk write cleans up the private temporary generation.
It never reads or replaces `current`, `previous`, the user profile or
running Python/GTK modules.

`setup/managed_archive.py:unpack_archive` is the matching **offline archive
gate**: it unpacks a `.tar`, `.tar.gz` or `.zip` candidate into a new private
scratch directory and returns the manifest `stage_local_snapshot` consumes.
It never uses `extract`/`extractall`; only ordinary files are written. It
rejects traversal and absolute paths, symlinks, hardlinks, devices/FIFOs,
encrypted zip members, duplicate/case/NFC collisions, file-vs-directory
clashes, Windows-reserved or non-portable names, control/bidi characters,
file-count/byte budgets, compression-ratio bombs and truncated/corrupt data
(including a cut gzip trailer), and removes the scratch tree on any failure.
It does not authenticate the archive; that must happen first.

`setup/managed_source.py` is the **trusted acquisition** step (#580). It pins
the exact selected `refs/heads/<channel>` commit (never `FETCH_HEAD` or a tag),
requires signed provenance through the user's own Git keyring (`git
verify-commit`, or a signed tag on that commit), exports that commit through the
archive gate and returns the complete SHA-256 manifest for
`stage_local_snapshot`. Any failure raises before staging, leaving the
installation, `current`, `previous` and user data untouched. It never switches a
generation and never runs pip, GTK or candidate code.

`setup/managed_activation.py` is the **offline activation state machine** (#581).
`activate()` re-hashes a staged `releases/<sha>` (dirty, extra, missing or linked
files refuse), runs a caller-supplied GUI-free health probe, then replaces ONE
owner-only file, `active.json` (`current`/`previous`/`seq`/`runtime`), via
temp + fsync + `os.replace` + directory fsync. Release trees are never renamed or
deleted. A journal (`planned -> probed -> switched -> acked`, or
`rolled_back`/`aborted`) and an exclusive, expiring per-install lease (hard-link
acquire; liveness is by expiry, never PID; another user's lease fails closed)
make `recover()` replay idempotently after a crash at any step. The new primary
must `acknowledge()` its exact commit before the lease expires; a wrong commit,
late acknowledgement or explicit `rollback()` restores the previous reference
(including its recorded runtime). `staged_notice()` gives the "staged, not yet
running" text. It signals no process and starts nothing.

An idle installer cannot claim that a new primary is healthy. It records
`awaiting_launch` after the hash and GUI-free probe pass, then releases its
lease. On the next launch, the launcher re-hashes and probes the generation,
acquires a fresh bounded lease, starts that exact commit and acknowledges only
the primary's readiness receipt. A failed probe or process start rolls back;
crashes before the next launch preserve the pending generation without
pretending it was acknowledged.
`setup/managed_startup.py` is the **launch-time half** (#581): the launcher
`settle()`s an interrupted transaction, runs the hash-verified, probe-healthy
`releases/<sha>` instead of the flat tree, and `acknowledge()`s the switch once
the new primary publishes the exact commit it loaded (through
`SMOOTHCAST_ACTIVATION_READY`; a generation records that commit in
`src/.smoothcast-build`). A broken or tampered activation always falls back to a
launch that keeps working. No zero-downtime claim is made until a real stream
survives an update end to end, and native launcher/MSI evidence remains
#581/#533.

**Shared runtime (deliberate decision, #581).** A staged generation does not
build its own pip environment. It runs on its own venv when one is present in
the release, and otherwise on the installation's single runtime venv, which
`managed_activation.runtime_reference()` validates, fingerprints and records at
activation (`managed_probe.install_runtime()` locates it). The launch-time half
re-verifies that exact interpreter and probes the release with it; a moved or
replaced Python/GTK installation refuses the generation and falls back to the
flat build instead of silently using a different runtime. Re-activating the
current commit is refused unless a newly verified runtime is being recorded.
This is the deliberate shared-runtime decision the #581 handover asked for; a
per-generation native environment remains out of scope.

**The installed updater now installs managed generations (managed-first,
#581).** `setup/auto_update.py:install_update()` exports the qualified staged
commit through the archive gate, stages `releases/<sha>` (free-space gated),
and activates it on the recorded shared runtime; the bootstrap installer stays
the compatibility path for candidates the install-owned runtime cannot run yet
(for example a build that adds a dependency), so update liveness never depends
on a runtime upgrade. `managed_running_commit()` / `launched_app()` map the
installation's identity to the generation the launcher will actually run, and
`version.installation_root()` binds a generation primary's first-paint receipt
to its installation, so the updater and the UI can verify the live build.
A rollout is still **not** claimed: when a managed switch is not confirmed,
`rollback_managed_switch()` (the updater still holds the activation lease)
rolls it back explicitly and relaunches the fallback build; a crashed updater
is still covered by the next launch's settle via the journal. Native
launcher/MSI evidence remains tracked in #580–#582/#533.

### P0 channel policy (#579, slice A)

The validated persisted `update_channel` setting is `develop` by default,
or `main` when explicitly selected in Preferences → Appearance → Updates.
Read-only checks fetch the exact selected remote ref and pin the candidate SHA,
report the selected channel, and never modify the running checkout. Develop
may report a changed commit even if the semantic version has not advanced.
Signature verification remains on by default, and check-on-startup remains
opt-in until an immutable, independently health-checked staging transaction
exists. Do not mistake the channel preference for automatic install consent.

**High-priority installer hazard:** the existing `setup/install_location.py`
`installed_sources` context manager renames and copies source directories at
the installed path. Its rollback protects from many setup failures but does
NOT guarantee uninterrupted running application code, nor safe concurrent
reinstall. **Do not invoke it as a live updater.** The P0 implementation must
introduce immutable fully staged releases, a stable launcher, separate venv
per generation, activation/rollback journal and exact new-generation health
acknowledgement before enabling background installation. Native MSI/package
installs follow their own signed installer mechanisms.

### What counts as idle before the single daemon restarts (#5600)

The installed daemon is still one process, so an update restart cuts everything
it serves. Until the casting and mesh services have their own lifecycles, the
idle gate is the only protection. `portal_update_runner.attach_daemon` asks one
predicate before preparing, before reserving admission and again before quitting;
`network_recovery.recover_if_idle` asks the same one. It is busy while any of
these is true:

- the room owns a cast that is loading, playing, paused or buffering;
- a browser upload, link download or inbound mesh copy is in flight;
- a room screen reports `loading`, `playing`, `paused` or `buffering`
  (`portal_update_runner.WATCHING_STATES`); a screen that stops polling
  expires after `portal_screens.SCREEN_TTL`;
- a media body is being delivered (`media_activity`, fed by `portal_media`
  and the mesh file relay: browser playback, a
  converted stream, or a mesh peer reading or relaying a file), or one of at
  least `LINGER_MIN_BYTES` ended less than `LINGER_SECONDS` ago. The linger
  covers the gap between one player's range requests.
  Small reads from one address add up, because mesh playback reads 256 KiB at a
  time (#9323). The total drains over `VIEWER_WINDOW` (about 70 kbit/s), so slower
  periodic probes never hold an update off.
  Measured between two daemons: 0.5 s between reads at 6 Mbit/s, 4.5 s at
  500 kbit/s; the 30 s linger covers streams down to about 70 kbit/s.

A clip that a guest's browser has already buffered completely has no stream
open, so the gate cannot see it once the linger has passed (measured with
Chrome: a 1.8 MB clip stops holding the gate 30 s after download; a 114 MB film
holds one connection, and the gate, through play, a 50 s pause and resume). The
page covers that case: on a changed build it leaves a local player that reports
`scLocalPreview.active()` alone and reloads only when that playback ends or is
stopped.

Unreadable evidence counts as busy. This only defers the restart; it does not
keep a stream alive across one. Another app's cast on the receiver is observed,
not owned, and does not defer the restart.

### Restart scope (#1971)

`setup/restart_scope.py:classify` decides whether a candidate patch needs a GUI
bounce from the **actual file diff** between the running build's manifest and the
candidate's: it is never trusted from a declaration. `none` means the running
process's loaded code is provably byte-identical, with an identity-only
`src/version.py` bump (a changed `MAJOR`/`MINOR`/`PATCH`/`BUILD_ALLOCATION`
only) excepted because every ticket already advances PATCH. Anything else is
`core`, and unknown, unreadable, malformed or oversized input fails safe to
`core`. The classifier is pure and offline: no GTK, filesystem, network or Git
access of its own, and it reads no file except `src/version.py`. It emits no
`service` scope (see the in-process reload decision); wiring the verdict into
staging, the UI or activation is separate work.

The updater computes this verdict when it stages a candidate (against the running
build) and stores it as the owner-only `restart_scope` object in the staged
`staged.json` display marker, where `src/update_facts.py` reads it back offline
for the status facts. It is informational only: it does not change staging,
`decide_flip`, activation or any restart behaviour.

The same staging path records a `candidate_identity` label (the candidate's
patch, proven commit datetime and release name) in that marker. A separate,
initially hidden **Next** badge in the header shows it beside - never in place
of - the running-build identity, so the running build is never relabelled by a
pending one. `src/update_button.py` updates that badge from the existing
off-thread check result: the installed runner computes the validated label
during its background check (no staged-state read on the GTK main loop) and
`src/update_facts.py` exposes it offline to Preferences and the room.

## What the web page shows during an update (#2285, #2279)

- **Status on the home screen.** `GET /api/update` carries a `home` block built by
  `portal_update_status.home_status`: a headline, one line of detail, a tone, and at most one
  action (check or update, host only). The page renders it as a line at the top of the room and
  polls every three seconds while `busy`. The first read after start triggers a check when the
  runner is still idle, so the line is never blank.
- **Honest button.** It says "Update and restart page" only when `restart_scope` is not `none`.
- **A bounce is not a guess.** After the host confirms, the page waits for the portal to stop
  answering and answer again, then reloads behind the existing splash. If the portal never went
  down (nothing needed a restart) it just refreshes the status.
- **Stale tabs rejoin.** A restart drops every in-memory session. The 401 body now carries
  `stream_epoch`, which is new per server run. A tab that was joined to an open room and sees a
  different epoch logs in again with its saved name; the same epoch (an expiry or a host revoke)
  and every PIN room still ask for a fresh authorised login (#317).
- **Not yet done.** The mesh and heartbeat services still stop together with the portal in
  `reload_house_services`, so a portal bounce is not yet invisible to the rest of the mesh.

## Current S0 implementation (already on develop)

- `src/update_control.py:check_release`: opt-in, bounded read-only remote Git release check after the first UI frame. Dirty/non-release/diverged checkouts and frozen distributions are skipped. A candidate's immutable ref, version and signature are checked; **no working-tree files change**. `refresh_checkout(enabled=True)` remains a legacy **explicit** maintenance API, disabled by default and never called from the GUI.
- `src/cast_control.py`: background check is optional and daemonised, only reports on the GTK main loop. Re-activation and focus compare both the **on-disk semantic release** and the **local Git HEAD** with identities captured at process start. Same-version commits therefore still prompt a truthful one-time restart notice; the Git metadata reader is offline, bounded and never starts a Git subprocess. No hot reload and no forced playback stop.
- `setup/launch.py` and `smoothcast`: detect/activate the primary before expensive bootstrap. Do not kill from /proc PID-only scans if D-Bus fails; preserve the possibly active process and refuse a duplicate. Command-line media forwarding still goes through GApplication.
- Portable regression tests cover opt-out/legacy settings, signed and unsigned candidate checks in temporary Git repos, non-mutating checks, version parsing, dirty/diverged branches, unrelated fetched tags, singleton refusal, no PID-only termination and early activation. Full native GUI/receiver evidence is separate (#209/#208).

## Remaining release lifecycle acceptance

### S1 — trusted discovery and review

A typed update state should distinguish `disabled`, `checking`, `not-eligible`, `up-to-date`, `available`, `untrusted`, `offline`, `failed`, `staged`, `restart-ready`, `installing` and `rolled-back`. Never return a false “up to date” when the network failed or the branch is ineligible.

An **Updates** page should show the running release, installed release, signed candidate and release notes, with explicit **Check now**, **Download & verify**, **Install after playback**, **Later** and diagnostic/cancellation states. A click must report exactly what it does. No startup network traffic without consent.

Candidate manifests: `{version, channel, platform, arch, commit, sha256, signing_identity, installer_kind, min_os, published_at}`. Validate every bound, channel, OS, architecture, signing identity and monotonic version. Acquire over HTTPS but **trust the signed digest**, not transport or release-note text.

### S2 — staged, transactional installer

Preferred native mechanism is **signed WiX/MSI** on Windows (#531–#538), notarised signed .app/update package on macOS (#216), Flatpak/OS package manager on Linux (#263), or the source-installer's own transaction (#350). Do not hand-roll a Windows directory swap behind MSI.

For source installs, use:
```
installation/launcher          # stable, owned entrypoint
installation/releases/<sha>/   # immutable full runtime with checksum manifest
installation/current           # proven atomic generation reference
installation/previous          # known-good rollback target
user-data/                     # never part of version switch
```
No two-step delete/recreate masquerading as atomic. Require disk space for two generations. Reject unsafe archive entries (absolute or `..` paths, escaping symlinks, duplicates/case collisions), invalid signatures, wrong architecture, missing native dependencies and untrusted install scripts. Stage privately, verify and run GUI-free health probes **before** touching the current generation.

State machine: `idle → checking → available → downloading → verified → staged → restart-ready → draining → installing → health-check → committed`; every stage supports a bounded, reasoned error and safe rollback. Persist a versioned, owner-only transaction journal atomically so duplicate clicks, crash/restart, stale lock and replay cannot apply twice.

**Drain is not an automatic stop.** If casting, wait until idle, request explicit restart, or use a proven receiver-preserving handoff (#426). Installer owns the per-user installation lease, waits for old primary exit, switches the generation using an OS-verified atomic operation, starts a private health probe and commits only after the exact new SHA acknowledges healthy startup. On failure, restore previous generation without touching user data.

### S3 — native singleton and stale-owner recovery

Linux: D-Bus primary plus an explicit health acknowledgement. Windows: per-user named mutex and authenticated same-user IPC; macOS: OS-native app activation plus equivalent acknowledgement. Require launcher identity across checkout, shortcut, packaged app and update generations. A successful D-Bus method call alone is not proof the window rendered.

A hung owner is **not safe to kill based on a timeout**. An explicit recovery action must inspect actual current-user owner, exact executable/script identity, process creation time and generation lease, rechecking before each termination and preserving stream helpers. Unknown or PID-reused identities fail closed. On crash, stale metadata is only a hint for verification, never a kill authorisation.

## Acceptance matrix

- **Read-only check:** no Git/network by default or under old persisted settings; no working-tree changes; no attempted Git/pip from frozen app; signature rejected; tag fetch cannot change selected SHA; downgrade, same version, diverged/dirty/dev checkout and malformed/oversized version rejected.
- **Transaction:** kill/power-loss injection at every download, verify, persist, generation switch and relaunch step; simulate disk full, missing permissions, shared lock, tampering, Unicode paths, duplicate requests, bad/expired signatures and rollback. Prove last good release and all user data survive.
- **Singleton:** simultaneous launches, D-Bus unavailable/hung, PID reuse, another user/checkout, missing or stale shortcut, abrupt primary crash, installed newer than running, active Cast. Never kill the wrong PID or start two primaries.
- **Qualification:** headless regressions on every appropriate CI lane; isolated Xvfb native GTK only where required; signed MSI A→B→repair→uninstall on Windows; macOS/Linux native launch; actual receivers under #208. Never claim an unsigned portable test qualifies the packaged release.

**Scope boundary:** Current S0 is a safety improvement, **not** a complete one-click update. #138 remains open for S1/S2; #540 remains open for S3 native recovery and acknowledgement. Any solution that reintroduces live Git pulls, implicit update consent or PID-only kills violates this document.

## Installed copies fetch an archive, not a clone (#1695)

`setup/managed_fetch.py` stages the exact develop SHA from `codeload.github.com` over HTTPS
(stdlib only: no `git`, no `wget`, same on Windows, macOS and Linux), unpacks it through the
bounded `managed_archive`, and writes `src/.smoothcast-build` (SHA, commit date) for the
revision readers. Tip lookup falls back to the GitHub API when `git` is missing; forward
ancestry uses the API compare endpoint. A bad signature GitHub reports as invalid is still
refused. The git clone path remains only as a fallback inside `auto_update.stage_installed`.
See the section at the top for the full no-checkout rule.

Not yet proven: activation on Windows and macOS (`auto_update.main` and
`installed_update.refresh` are still Linux-gated), and the historical `latest_qualified_tip` diagnostic history walk
still wants a git cache (it degrades to the plain tip without one). Needs a native
two-consecutive-update run on each platform.
