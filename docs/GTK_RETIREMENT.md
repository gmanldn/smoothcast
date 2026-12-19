# GTK retirement plan (#2007)

> **Historical plan, status updated 9 December 2026.** The canonical `sc.py` now starts or attaches to the GTK-free daemon and opens the web UI, with no native-window fallback. `src/sc_core_daemon.py` builds the owner, receiver port and hosted portal; Linux MPRIS uses dbus-fast. The old blocker, native-module inventory and numbered target steps below document the pre-cutover migration, not present runtime prerequisites. See [Mesh2 lifecycle](MESH2_LIFECYCLE.md) for current architecture and [release flow](RELEASE_FLOW.md) for outstanding exact 2.7.0 qualification. Do not revive deleted code or treat the historic plan as a runbook.

Goal C: SmoothCast becomes a supervised media service with one web UI; GTK is
removed only after headless parity. This file is the dependency-ordered deletion
plan. Ratchets: `tests/test_gtk_retirement.py` (GTK-dependent and GTK-runtime sets
only shrink), `tests/test_web_desktop_parity.py`, `tests/test_prefs_row_inventory.py`,
`tests/test_menu_item_inventory.py`, `tests/test_native_button_inventory.py`
(all three KNOWN_GAPS are empty on develop, so no native row lacks a web control).
Parity of *controls* is not parity of *ownership*: see the blocker below.

## Blocker (do not delete native code until closed)

`src/sc_core_daemon.py` (`launch.py --core`) refuses every command with
`no_receiver_owner`. The receiver owner, queue, session, lifecycle and the portal
host all live as mixins on `cast_control.MainWindow` / `CastControlApp`
(`cast_session`, `cast_queue`, `cast_lifecycle`, `cast_portal_host`,
`cast_portal_room`, `cast_app_lifecycle`). The web UI is served by the GTK process.
Until a GTK-free process owns receivers and serves the portal, every native module
below is load-bearing. (Web-first launch today still has the unpresented GTK window own
receivers and the portal; the daemon re-hosts that same engine.)

## Native surface (all imported only through `cast_control` or `cast_ui`)

- Import-time GTK (`GTK_DEPENDENT`): cast_control, cast_widgets, preferences_ui.
- Runtime GTK via `gi_lazy` (`GTK_RUNTIME` extras): cast_app_lifecycle, cast_av,
  cast_discovery, cast_lifecycle_actions, cast_portal, cast_portal_host,
  cast_portal_room, cast_queue, cast_remote_url, cast_settings, cli, mesh_ui,
  mpris, idle_chrome, jank_ui, selftest_hold, interaction_benchmark, error_banner_ui,
  peer_discovery_ui, update_button, text_fit, picture_check, queue_selection, queue_row_ui,
  find_ui, panel_ui, cast_ui, gui_link_add, plus the `*_ui` / `preferences_*_ui` pages.
- Entry points: `src/cast_control.py::main`, `setup/launch.py` (spawns the GTK app,
  `--core` is the only headless path; `--native-window` stopgap #2862), `sc.py`, `src/cli.py`, `src/frozen_entry.py`.
- Tooling: `scripts/gui_*`, `scripts/test_gui_isolated.py`, `scripts/visual_gallery.py`,
  `scripts/ci/{audit_accessible,install_gtk_import_deps,ux_copy_lint}.py`,
  `scripts/claude_hooks/block_gui_launch.py` (keep until the last GTK launcher is gone).
- CI: `develop-regressions.yml` GTK venv preflight, `docs/CI_GTK_BOOTSTRAP.md`,
  `SELFHOSTED_GTK` lane, `verify.yml`, `portal-security.yml`.
- Packaging: `packaging/SmoothCast.spec`, Flatpak manifest, `Product.wxs` (GTK4
  runtime), `setup/native_runtime.py`, `setup/bootstrap.py`, `setup/managed_*`.
- Tests that import gi (about 60 files, e.g. test_cast_control_robustness,
  test_panel_ui, test_preferences_*, test_a11y_inventory, test_visual_design).

## Owner ruling (2026-12-03, #2007)

Supersedes any earlier opt-in or soak wording:

- The headless daemon becomes the default launch.
- GTK is deleted in one go. No `--gtk` opt-in, no auto-fallback to GTK, no soak release
  with both paths shipped.
- MPRIS is ported to the daemon using `dbus-fast` (GLib-free; adds a dependency, so
  packaging must carry it).
- Dropped, no replacement: tray, notifications, global shortcuts, desktop drag-drop.
  Record in #2007; remove their tests and ratchet entries in the deletion PR.
- Packaging and CI cleanup follow the code deletion, in later PRs.
- #2862 (`--native-window` plus a 20 s fallback in `web_launch`) is a temporary stopgap
  and goes away with the GTK deletion.

## Ordered steps (each its own small PR)

Status: SHIPPED = on develop; TARGET = not started.

1. SHIPPED: docs and ratchets (this file, `tests/test_gtk_retirement.py`,
   `tests/test_headless_gi_static_ratchet.py`). The exact deletion inventory (modules,
   tests, scripts, CI, packaging, PR order, risks) is `docs/GTK_DELETION_MANIFEST.md`,
   kept truthful by `tests/test_gtk_deletion_manifest.py`.
2. TARGET: daemon receiver owner, as a re-hosting of the same engine, not a new one.
   Already shipped: `HeadlessOwner` (ReceiverPort), `RoomService`, per-user flock
   singleton for sc-core (duplicate launch refused). Still stubs: `make_ports`; no port
   is attached. `ReceiverPort` is far thinner than `cast_session` (streamer, restart,
   adoption, deferred seek, DLNA, recovery, watchdog), so do not reimplement the engine.
   Add GTK-free `src/cast_host.py`: `HeadlessHost(SessionMixin)` with the same attribute
   contract as `MainWindow` and a `UiSink` port that absorbs view calls
   (`refresh_controls`, `rebuild_queue`, toast, console, now-playing) into a state
   snapshot/event bus read by the portal and MPRIS. No edits to `cast_session`,
   `streamer`, `startup_cleanup` or `dlna` until slice 6 is green. Slices, each
   revertable, default launch unchanged until slice 9:
   1. Contract inventory: `tests/test_host_contract.py` listing the `MainWindow`
      attributes used by SessionMixin, cast_path, portal and queue (about 50;
      `_refresh_controls` is the biggest).
   2. `queue_core.py`: move `cast_queue` logic (submit, enqueue, remove, clear,
      checkpoint save/restore, recents) behind `QueuePorts`; the controller keeps dialogs
      only. `ROOM_CHECKPOINT_FILE` must stay equal to `cast_widgets` (tested); keep
      revision/CAS (`expected_revision`) semantics by moving code verbatim.
   3. `lifecycle_core.py`: shutdown sequencing, stale-state flush, `shutdown_plan`,
      restart intent, diagnostics; `confirm()` port (headless default proceeds per
      `shutdown_plan`). Each `cast_lifecycle_actions` recovery prompt needs a portal
      banner/command or an owner-approved headless auto-choice first. A delayed close must
      never stop a live cast unless the user asked.
   4. `portal_host_core.py` and `portal_room_core.py`: library indexer, mesh library,
      roster, room lock, status publish, upload target; widget sync stays in GTK mixins
      (QR becomes a portal endpoint).
   5. `cast_portal.PortalController` binds to `HeadlessHost`; `web_launch.host_url`
      unchanged.
   5 (landed with `src/cast_host.py`): `HeadlessHost(SessionMixin)` satisfies `HOST_CONTRACT`;
      `UiSink`/`RecordingSink` absorb view calls; `PortalController` binds to it
      (`host.settings_effects`, `host.ui.peer_links`). Queue logic reuses `QueueController`
      methods by adapter until `queue_core` lands. Gap for slice 7: `_poll_device`/`_poll_done`
      (widget-heavy in `cast_discovery`) is the `poll_port` hook.
   DLNA parity (so TV users keep casting): `src/dlna_receiver_port.py` is the GTK-free DLNA
   `ReceiverPort` over `dlna.Session` and the AVTransport/RenderingControl calls, with
   `DlnaStatusPoller` feeding position and state into `RoomService.observe_receiver_status`;
   `src/receiver_ports.py` picks cast or dlna by spec (`host:port`, `DLNA · name · host`
   catalogue key, or description URL). Tested against the fake renderer
   (`tests/test_dlna_receiver_port.py`, `tests/test_headless_e2e_dlna.py`); UNVERIFIED on a
   real TV. Landed: the web Receivers panel lists DLNA rows as selectable
   (`headless_discovery.ReceiverDirectory`: `POST /api/receivers` select builds the port through
   `receiver_ports.make_receiver_port`, starts `DlnaStatusPoller`, persists the name, rebinds by
   name after a scan); `tests/test_headless_e2e_dlna.py` selects, plays, pauses, seeks and stops
   through the portal with `gi` blocked. Still TARGET: the `SMOOTHCAST_RECEIVER` env path
   (`sc_core_steps.make_receiver`) is cast-only.
   6. Characterisation tests for the session engine with fakecast (cast, pause, seek,
      stop, next, finish, failed LOAD, receiver drop/adopt). This is the safety net
      before any `cast_session` edit, which then needs its own plan-mode PR.
   7. `SessionReceiverAdapter` plus real `make_ports` in `sc_core_daemon`. Single owner:
      take the core.sock lock first, then refuse if a GTK app owns the app id; GTK refuses
      symmetrically when the daemon is live; never share. 7a: extract a GTK-free device
      catalog from `cast_discovery` (`DeviceCatalogState` exists).
   8. Port MPRIS (below) and run the daemon via `launch.py --core` for parity checks.
   9. Cutover (below).
3. TARGET (gate before slice 9): `tests/test_headless_e2e_fakecast.py` does not exist
   yet. Isolated HOME/XDG/config, `FakeCastReceiver` on loopback, `src/sc_core_daemon.py`
   as a subprocess with `gi` blocked, asserting over the local API socket and the
   authenticated portal: (1) `no_receiver_owner` before attach; (2) select, queue, play,
   fake sees CONNECT/LAUNCH/LOAD and fetches media; (3) pause/resume/seek/volume reach
   the fake; (4) portal guest join, queue add/remove, CAS conflict rejected; (5) finish
   auto-advances, stop releases ownership with no leaked streamer/ffmpeg; (6) refused LOAD
   and receiver drop are reported, not silent; (7) second daemon gets ALREADY_RUNNING and
   daemon plus GTK probe yields exactly one owner; (8) SIGTERM mid-play stops cleanly and
   saves state, restart offers the checkpoint, update-restart (`restart_scope`) does not
   interrupt live playback; (9) MPRIS on a fake bus. UNVERIFIED until it runs in CI on a
   runner without PyGObject; fakecast only, no claim of real-receiver parity.
4. TARGET: cutover (owner-decided, slice 9). `setup/launch.py`, `sc.py`, desktop entry
   and managed-update restart start the daemon and open the browser (coordinate with
   #1695 `setup/installed_update.py`, #580 staging, `setup/restart_scope.py`). In the same
   change, delete the GTK window in one PR: cast_ui, cast_widgets, panel_ui, find_ui,
   preferences_*_ui, queue_row_ui, mesh_ui, bookmark_ui, library_folders_ui, playlist_ui,
   update_button, text_fit, picture_check, cast_control, the #2862 stopgap, and the
   dropped integrations (tray, notifications, global shortcuts, drag-drop) with their
   tests. Shrink `GTK_DEPENDENT`/`GTK_RUNTIME` in the same PR. No `--gtk`, no fallback.
   Parity ratchets never fail on deletion (stale gap entries are ignored by design).
5. PARTLY SHIPPED: MPRIS port (slice 8, before cutover). `src/mpris_service.py` (GTK-free,
   in `SERVICE_CORE`) holds the pure layer (snapshot, track ids, metadata, `MprisService`)
   that `mpris.py` re-exports unchanged, plus `Ports`, `DbusFastBus` and `start`/`stop`.
   Transport: optional `dbus-fast` (extra `mpris`, pure Python, lazy import, own thread and
   asyncio loop, commands run on a one-thread executor so a slow portal call never stalls the
   bus). No Linux, library, session bus or free name: one log line, `start` returns `None`;
   it never starts a bus and never blocks. `CanRaise`/`CanQuit` false. The daemon wiring
   shipped (73898eea, `headless_portal.start_mpris`); gate scenario 9 claims the name on a
   private `dbus-daemon` wherever dbus-fast is installed (skipped, UNVERIFIED, elsewhere).
   It also drives Pause, Seek, SetPosition, Play and Stop through that bus to a loopback
   fake Cast receiver. The daemon publishes the loaded Cast source's duration so MPRIS
   exposes seek after LOAD settles and clears it after stop.
   Still TARGET: a real-session check. Wiring as shipped, from the daemon after the owner
   and portal status exist and before serving; `stop()` during shutdown:

   ```python
   import mpris_service
   mpris_service.start(mpris_service.Ports(
       state=mpris_service.StatusState(lambda: owner._portal_status.read()),
       commands=mpris_service.PortalCommands(send)))  # send(action, payload)
   ```

   `send` must reach the same serialized owner path as the portal (`portal_dispatch.dispatch`
   with the owner scheduler, actions `play_pause`, `stop`, `next`, `previous`, `seek` with
   `{"value": seconds}`); it may block (it runs off the bus loop) and may raise (logged).
   `StatusState` maps the portal `status` document; use a custom `StatePort` for richer ids.
6. SHIPPED: deleted `gi_lazy` and its lazy tests (`GTK_RUNTIME` is
   empty).
7. TARGET, after the code deletion: remove GTK from CI (regressions GTK venv,
   SELFHOSTED_GTK lane, CI_GTK_BOOTSTRAP, audit_accessible, gui_* scripts,
   test_gui_isolated) and from packaging (spec, Flatpak, MSI GTK runtime, native_runtime
   GTK probing); add `dbus-fast` to packaging. Retire `block_gui_launch.py` and the
   AGENTS.md "never launch the GUI" rule last.

Step 2 progress (GTK-free services, all in `SERVICE_CORE`; no module has left
`GTK_RUNTIME` yet because the window mixins still hold dialogs):
- `portal_status_view.build(host, title=...)`: the portal `status` document
  (was inline in `cast_portal._portal_handle`). Tested through `portal_dispatch`
  with `gi` blocked in `tests/test_headless_portal_gi_free.py`.
- `queue_core` (enqueue, remove, clear, room checkpoint behind `QueuePorts`) and
  `portal_cast_upload` (`cast_upload`, `command` with an injected clock): `queue_core`
  is wired into `cast_queue` (thin adapter); `portal_cast_upload` awaits `cast_portal` wiring. Tested with `gi` blocked in
  `tests/test_headless_queue_core.py`.
- `session_plan` (next/previous target, finish plan, speed clamp, failed-attempt history):
  pure decisions, tested with `gi` blocked. Wiring `cast_session` and `cast_portal` to
  `session_plan` / `portal_cast_upload` is a follow-up (those files were leased).

## Cutover plumbing (#3239)

`src/daemon_launch.py` (GTK-free): the daemon publishes `core.json` (pid, URL, PIN only when
required) in the runtime dir after the portal binds, persists `portal_port`, and writes the
live-build and activation receipts the updater waits for. `portal_environment` derives bind
address, port and `house_pin_enabled` from the profile; `start`/`attach` are the launcher side.
Receiver discovery and selection (`src/headless_discovery.py`, #3247): `ReceiverDirectory` runs a
bounded background scan (Cast mDNS plus DLNA/SSDP via `device_discovery_core`, one in flight),
publishes `receivers` in the portal status and serves host ops `list`/`select` on
`POST /api/receivers`. `select` switches the owner (refused while casting)
and persists `device`/`device_uuid`; a restart reconnects (saved IPv4 at once, named after the scan).
`SMOOTHCAST_RECEIVER` stays an explicit override. DLNA rows are listed but not selectable: there is
no headless DLNA port yet. UNVERIFIED on a real LAN/TV (tests inject the scan source; the harness
fixture env is honoured only under `SMOOTHCAST_TEST_CONTEXT`).
BLOCKER for the default flip: DLNA playback in the daemon (no Windows gap any more, see #3249).

## Windows daemon (#3249)

`src/ipc_platform.py` is the one module that splits by OS (Linux/macOS unchanged: Unix socket,
0700/0600, SO_PEERCRED, `flock`). On Windows the endpoint file (`%LOCALAPPDATA%\...\runtime\core.sock`)
holds `{port, token, pid}` for a 127.0.0.1-only TCP listener; the client sends the token first;
singleton is `msvcrt.locking`; pid liveness is `OpenProcess` (never `os.kill(pid, 0)`, which
terminates the process there). UNVERIFIED on a real Windows 10/11 host (tests fake `msvcrt`,
`kernel32` and delete `getuid`; the loopback transport is real). Known gaps: the profile ACL
(not an explicit DACL) is the privacy boundary; the daemon is spawned `DETACHED_PROCESS`, so
`terminate()` is a hard kill with no state save (the supervisor uses the stop file instead); macOS peer credentials
and Windows MPRIS/`ps` discovery in `setup/launch.py` (`ps -U getuid`) belong to other tickets.

### Opt-in Linux boot service (maintenance interlock)

From the **installed** application, not the development checkout, stop any
existing SmoothCast owner, then (once the installed build supports this):

```sh
sudo loginctl enable-linger "$USER"
cd ~/.local/opt/smoothcast   # or your registered installation directory
python3 setup/boot_service.py --enable
systemctl --user status smoothcast-core.service --no-pager
journalctl --user -u smoothcast-core.service -n 30 --no-pager
```

The unit owns the foreground daemon, with bounded automatic restart after an
unexpected exit. It starts without a desktop login or browser and prints the
room URL after readiness. An active systemd process alone is not proof the
room is serving. Use the reported URL from a browser. Network availability
and real receiver playback still need native boot qualification.

**Maintenance limitation:** while registered, this first safe rollout defers
automatic and manual updater transactions and source-copy installations, even
between service restart attempts. The service holds both existing installation
locks for its lifetime; the registration marker persists across crashes.
Do not launch another owner with a desktop shortcut or standalone --boot.
To update, first disable the unit with the provided command (a plain stop
deliberately keeps the maintenance fence), perform normal qualified maintenance,
stop any detached primary created during maintenance, then enable again:

```sh
python3 setup/boot_service.py --disable
# Perform the normal qualified update/installation while the service is disabled.
# Stop any detached owner before re-enabling.
python3 setup/boot_service.py --enable
```

A failed registration keeps the maintenance fence; use the disable command
to recover after inspecting the journal. The installed tree must include this
support; older independent launchers/installers are not supported for concurrent
maintenance. Coordinated rolling service updates are the next milestone, not
a capability claimed by this initial unit. No service is enabled automatically
during setup; the global GTK cutover remains separately gated.

### Portless LAN entry

The primary room claims `smoothcast.local` over mDNS. Browsers do not use
the DNS-SD service port when a user types a plain HTTP URL. When port 80
can be bound on the room's private interface, SmoothCast serves a bounded
GET/HEAD root redirect to its actual room port and reports the portless
entry URL. Authentication stays on the original portal. If the port is
occupied or requires privilege, the explicit high-port link remains
authoritative; no privileged process, OS-wide policy change, or takeover
of an existing web server is attempted. A separately configured,
administrator-owned LAN-only HTTP redirect to the actual room port can
provide the same entry on hosts where direct binding is unavailable.
Clients still require working multicast DNS (or equivalent local DNS)
and LAN reachability; isolated guest networks and clients that do not
resolve .local need the numeric room URL.

### Unattended boot (before the default cutover)

The launcher selects a verified daemon entry from the current or previous
managed generation, pairing its source root with the verified interpreter.
An unacknowledged switch requires the matching generation and a fresh
private receipt from the child it spawns; attaching to an existing daemon
does not acknowledge an activation. An unconfirmed newly started child is
stopped and normal journal recovery remains authoritative. Plain `--boot`
still detaches; an OS service uses the foreground mode below.

**Foreground (service) mode.** `python3 sc.py --boot --foreground`
(`SMOOTHCAST_BOOT_FOREGROUND=1` with `--boot` still works; the child never
inherits the variable; generated service units use the flag) runs the same verified-generation
launch and receipt, then stays attached: the child keeps the service's process
group and journal output, SIGTERM/SIGINT/SIGBREAK is forwarded once (the
daemon's `lifecycle_core` exit saves state and stops a live cast, #3284) with a
30 s grace before a kill. Exit status: 0 after a requested stop; 75 when the
daemon left unasked (the updater's SIGTERM), so `Restart=on-failure` brings the
new build up; 3 when another daemon owns the profile (never restart-loop on it);
else the daemon's code. Windows graceful stop: a pid-bound private `core.stop`
file in the endpoint directory, polled by the daemon loop (`request_stop`);
`terminate()` callers in `setup/launch.py` and the updater still hard-kill there.
UNVERIFIED on a real service manager or Windows host (fakes only).

**Opt-in service definitions.** `python3 scripts/install_service.py` prints the
definition for this OS and writes nothing; `--check`, `--install` (writes and
enables for next login; `--start` also starts it) and `--remove` (deletes only a
file it generated) are explicit. Linux: `~/.config/systemd/user/smoothcast.service`
(`Restart=on-failure`, `RestartPreventExitStatus=3`, journal logging, `KillMode=mixed`;
run `loginctl enable-linger $USER` once to start at boot; `systemd-analyze --user
verify` passes). macOS: `~/Library/LaunchAgents/local.smoothcast.daemon.plist`
(`KeepAlive.SuccessfulExit=false`; launchd cannot exempt status 3, so another
owner means throttled retries). Windows: a logon Scheduled Task XML (`schtasks
/XML`, restart 5 x 1 min); Task Scheduler's End is a hard kill. Only the unit
syntax is verified; launchd and Task Scheduler behaviour is UNVERIFIED.

`python3 sc.py --boot` explicitly selects the headless daemon even if the
legacy launch preference is native. It starts or attaches to the singleton,
serves the configured web room and prints its URL without opening a browser
or starting a GTK window. Use this command for an unattended startup entry.
It preserves the normal installed-copy/freshness route and refuses older
handoff targets that lack boot support rather than starting their native UI.
No automatic OS startup registration is performed by this flag.
Boot-launched children inherit `SMOOTHCAST_LAUNCH=daemon` and
`SMOOTHCAST_NO_BROWSER=1` so an inherited updater can relaunch without a
display or a local window. Set both variables explicitly in independently
scheduled update services for a headless installation. Quiet starts report
the room URL, but never print the PIN to an unattended log. Do not use
the destructive clean/fresh flags with it. The global default flip and GTK
deletion remain gated on the headless acceptance suite.

**The flip is one line.** `DEFAULT_MODE = "daemon"` in `setup/daemon_default.py` (default
`"native"`; `SMOOTHCAST_LAUNCH=daemon` or `--web-daemon` opts in today). The desktop entry
derives `StartupNotify` from it (`scripts/install_desktop.py`). Prepared before the flip:
`launch.gui_instances` also matches `sc_core_daemon.py` (a native launch beside a daemon
prints its web URL and never reclaims it); `auto_update.request_primary_quit` sends SIGTERM
only to a pid named by `core.json`, owned by this user and running `sc_core_daemon.py`
(a GTK pid keeps gdbus); `managed_probe.entry_present` accepts either entry; `--minimised`
starts or attaches without opening a browser. Windows/macOS process discovery (psutil, `ps`)
and the SIGTERM path are UNVERIFIED (no host).

### Decisions for the owner before the flip (#2007 cutover prep)

1. **Daemon shutdown and a live cast.** Superseded finding: since #3284 a SIGTERM/SIGINT
   exit runs `lifecycle_core.shutdown(reason="signal")` (`headless_lifecycle`), which STOPS a
   live cast (`keep_streaming` is false, owner ruling). The old GTK handoff promise that the
   stream survives the updater's quit therefore does not hold for the daemon. The updater
   treats a daemon primary as having no qualified handoff (`gather_facts`), so a live cast
   defers the restart instead of being stopped by it. Re-adopting a stream across a daemon
   restart is not offered (UNVERIFIED, needs an owner decision and a fakecast test).
2. **Version skew.** The first update across the flip is run by the previous generation's
   updater, whose `gui_instances` only knows `cast_control.py`: after relaunching the daemon
   it sees no primary, reports the live build unverified and may roll back. Decision: ship
   the daemon-aware updater (`launch`, `auto_update`, `managed_probe` above) in at least one
   release before `DEFAULT_MODE` flips, so the updater that performs the flip understands it.
3. **Rollback to a pre-cutover generation.** The mode is read from each generation's own
   `daemon_default.py`, so a rolled-back generation launches what it launched then (GTK).
   The updater stops the daemon first (SIGTERM above) so the old GTK app does not meet a live
   core lock. A generation older than #3239 has a portal-less `--core` daemon: never start
   it from a newer launcher (the launcher reports the log path and exits non-zero; no silent fallback).

## Open parity evidence before step 5

- #2094 web controls now exist for every item once listed here (see
  `docs/WEB_DESKTOP_PARITY.md`): per-series `language_overrides` (05b7c812), speed with
  the configured custom speed kept, sleep timer plus `sleep_fade_seconds`, bookmarks
  (`portal_host_playback`), settings export and watched-state import (7eeecd01, #2598),
  and root-confined folder pickers (`portal_host_folders`, #3177). Owner rulings: no
  custom-speed dialog, About, tray, notifications, global shortcuts and desktop
  drag-and-drop are dropped. Ratchet gaps for shortcuts (#3186), Python threads (#3187)
  and the audio meter (#3064) are closed or in flight separately.
- Open: the daemon does not serve the host playback ops. `portal_host_playback.apply`
  calls `MainWindow` methods `HeadlessPortalHost` lacks (`_set_speed`, `_sleep_timer`,
  `_bookmark_current`, `open_recent`, `seek_to` and the favourites, shuffle and
  receiver-pin calls), so speed, sleep, bookmark add/open, recents and favourites work
  only under GTK. Folder ops and bookmark clear only touch `cfg` (headless UNVERIFIED).
- Controls exist is not behaviour verified: no real-receiver or Xvfb comparison is on
  file. Mark as UNVERIFIED until a headless end-to-end cast test passes against fakecast.

## Headless end-to-end harness (#3046)

`python3 -m pytest -q tests/test_headless_e2e.py` starts `sc.py --core` with `gi`
blocked, isolated HOME/XDG, loopback ports and a fakecast receiver, then drives the
real portal over HTTP (helpers: `scripts/headless_e2e.py`). Passing today: `gi`
blocked, daemon runs isolated, `queue.add` over the local socket, and the driver
against an in-process portal host. Strict xfail ratchets (delete the marker when one
XPASSes): only fake-receiver media reads remains (see below). The
daemon now hosts the real portal (`src/headless_portal.py`, env contract
`SMOOTHCAST_PORTAL_BIND/PORT/PIN`, owner scheduler, no GLib): login, add three, reorder,
remove, setting and status pass. A long `XDG_RUNTIME_DIR` falls back to `/tmp/smoothcast-<uid>`.
The daemon owns a receiver when `SMOOTHCAST_RECEIVER=host:port` is set (`src/cast_receiver_port.py`:
`ReceiverPort` over `PyChromecastBackend` plus `streamer.Session`; LOAD goes through
`src/headless_cast_helper.py` via `castctl.set_cast_helper`, because `catt` only reaches port 8009).
Play is accepted at once and loaded on a worker. The media-read step is blocked: the engine
advertises the LAN address to a loopback receiver (`streamer.host_ip`), which the fake refuses;
needs a loopback branch in that protected file. MPRIS is published by the daemon (`headless_portal.start_mpris`, a logged no-op without
dbus-fast or a session bus); its commands run through the owner scheduler. The GTK/daemon single-owner guard is
`owner_arbitration`: runtime-dir locks plus a per-profile `owner.lock` in the config dir, taken by
the GTK app and by the daemon at start; a daemon that finds it held attaches no receiver and
neither restores nor saves the checkpoint (gate scenario 7 passes, #3260). The daemon contract it expects is `Sandbox.service_env`.

## Daemon queue persistence (#3261)

`src/headless_state.py` saves the daemon's queue to the desktop's `room-checkpoint.json`
through `queue_core.save_checkpoint` (same private atomic writer) after every local-API or
portal queue change and at exit, and restores it once the singleton is held (never resuming
playback, as the desktop's recovery does). `status.room.checkpoint` reports what was
recovered; an unreadable checkpoint is kept for inspection, not replaced by an empty queue.
