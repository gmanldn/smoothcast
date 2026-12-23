# Isolated cast agent: design for owner approval (#3989)

Status: PLAN ONLY. No production code changes until the owner approves this document
(CLAUDE.md, "plan first" for `cast_session.py`, `streamer.py`, `startup_cleanup.py`,
`dlna.py`). Source baseline: develop `7a0f72ac`.

Owner ruling (2026-12-05): an update bounce must never affect casting. Casting runs in a
small, high-priority, robust **cast agent** that survives UI and daemon restarts and code
changes.

## 0. What runs today (correcting the ticket's premise)

- The live engine in the daemon is **not** `cast_host.HeadlessHost` + `SessionMixin`.
  Nothing in `src/`, `setup/` or `sc.py` constructs `HeadlessHost` (`cast_host.py` is
  imported only by tests). `sc_core_daemon.run` builds `sc_core_steps.make_owner()` (a
  `headless_owner.HeadlessOwner`) and `sc_core_steps.make_receiver()` ->
  `receiver_ports.make_receiver_port` -> `cast_receiver_port.CastReceiverPort` (over
  `streamer.Session`) or `dlna_receiver_port.DlnaReceiverPort` (over `dlna.Session`).
  Status comes from `receiver_watch.ReceiverStatus` (`sc_core_steps._receiver_status`).
- So the natural seam already exists: `headless_owner.ReceiverPort` (load, pause,
  resume, stop, seek, set_volume, set_muted, audio, refresh_audio) plus the status feed.
  The agent **re-hosts the port implementations unchanged** (same "re-host, do not
  rewrite" rule as `docs/GTK_RETIREMENT.md` step 2). `SessionMixin` is not moved.
- What already survives a daemon death, and what does not:
  - HLS: `streamer.Session._start_server` and `start_transcode` spawn `server.py` and
    FFmpeg with `start_new_session=True`; `start_direct` spawns the caster likewise.
    `SessionState` (`streamer.py`, `session.json`) records pids **and** creation times;
    `Session.restore` re-adopts only processes that pass `_pid_is_ours`. Good base.
  - But under systemd, `setup/boot_service.unit_text` sets `KillMode=mixed`, so a unit
    stop or restart kills every process in the unit's cgroup, new session or not.
    `setup/auto_update.qualified_handoff` already refuses a handoff unless the server
    and encoder are outside the service cgroup (`launch.systemd_service_cgroup`).
  - The pychromecast connection and `receiver_watch` feed are in-process threads.
  - DLNA: `dlna.ProgressiveFileServer` is an in-process `ThreadingHTTPServer`, and
    `dlna._stop_encoders_on_exit` (atexit) kills conversions. DLNA dies with the daemon.
  - `headless_lifecycle.ShutdownHost` sets `keep_streaming: False` ("the daemon owns the
    cast; nothing outlives it"), and `sc_core_steps.shutdown` runs
    `headless_lifecycle.shutdown(reason='signal')`, which stops a live cast on SIGTERM.
    `tests/test_headless_e2e_fakecast.py::test_scenario8_sigterm_mid_play_stops_saves_state_and_restart_offers_checkpoint`
    pins that. This conflicts with the new ruling (open question Q1).
  - `headless_restart.restart` refuses a `core` restart while live ("live_cast") and
    when idle ("core_restart_unavailable"); only scope `none` proceeds.

## 1. Ownership split

| Agent owns (survives daemon/UI restarts) | Daemon keeps | UI (web/MPRIS) |
| --- | --- | --- |
| Receiver connection and commands for the bound session: `CastReceiverPort`, `DlnaReceiverPort`, `headless_cast_helper` | Room, queue, roster, checkpoint (`RoomService`, `queue_core`, `sc_core_steps.ProfileCheckpoint`) | Unchanged; talks to the daemon only |
| `streamer.Session` (HLS server `server.py`, FFmpeg, caster), `dlna.Session` and its `ProgressiveFileServer`, DLNA prepare encoders | `HeadlessOwner` command admission, busy guard (INV-008), finish/auto-advance plan (`receiver_watch.next_item`, `session_plan`) | |
| Playback clock: receiver status samples (`receiver_watch.StatusFeed`), last position, duration, generation URL | Portal, MPRIS, mesh, library, discovery (`headless_discovery.ReceiverDirectory`), updater | |
| Session journal (`session.json` + agent journal), orphan cleanup of **its own** helpers (`startup_cleanup`) | Settings, telemetry, link jobs, uploads | |
| Raw status samples for external-cast observation on the bound receiver | Interpretation of external casts (`headless_external.ExternalPlayback`, duration lookups: network, settings) | |

Rules:
- The agent imports only engine modules: `streamer`, `server`, `dlna`, `castctl`,
  `cast_receiver_port`, `dlna_receiver_port`, `receiver_watch`, `startup_cleanup`,
  `process_identity`, `local_api_transport`, `ipc_platform`, `paths`, `task_runtime`
  and their closure. A ratchet test pins that closure (no `portal*`, `room_*`, `mesh_*`,
  `cast_host`, `cast_session`, `gi`).
- One session per receiver; the agent never decides *what* plays next, only plays what
  it is told and reports what happened.
- Non-survivable sources stay daemon-bound for v1: browser range sources
  (`streamer.ffprobe_browser`, `browser_range_transport.RangeSession`) and still-arriving
  uploads (`growing_http.input_for`) are served by threads in the portal process. The
  daemon marks such sessions `bounce_safe: false`, and the updater treats them as busy.

## 2. Process boundary, launch and supervision

Entry point: `python -m cast_agent` (new `src/cast_agent.py`), launched from a pinned
release directory: `managed_activation` never modifies `releases/<commit>` and
`managed_retire` keeps "any live SmoothCast process's generation", so a running agent
keeps its own code while the daemon moves to a newer generation.

Linux (systemd user session present):
- New unit `smoothcast-cast-agent.service`, written next to `smoothcast-core.service` by
  `setup/boot_service.enable` (same marker/ownership checks as `_assert_unit_owner`).
  Separate unit = separate cgroup, so `KillMode=mixed` on the core never reaches it.
- `Restart=on-failure`, `RestartSec=1s`, `KillMode=mixed`, `TimeoutStopSec=20s`,
  `UMask=0077`, `MemoryHigh`/`MemoryMax` (section 4). Not `PartOf=` the core unit; the
  core has `Wants=` the agent so starting the core starts the agent, stopping it does not.
- Without a user manager (dev checkout, no lingering): the daemon spawns the agent with
  `daemon_spawn.spawn_options(windows=False)` (detached `start_new_session`), outside
  the daemon's unit, via `systemd-run --user --scope` when available (UNVERIFIED).

Windows (UNVERIFIED on a real host, like `ipc_platform`):
- Daemon spawns the agent with `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP |
  CREATE_BREAKAWAY_FROM_JOB` (the last so a launcher job object cannot kill it). Optional
  per-user Scheduled Task "at logon" for restart-on-failure; graceful stop through a
  request file like `daemon_service.request_stop` (Windows `terminate()` is a hard kill).

macOS (UNVERIFIED): a per-user LaunchAgent `~/Library/LaunchAgents/<id>.cast-agent.plist`
with `KeepAlive={SuccessfulExit:false}`, `ProcessType=Interactive`; the daemon's
LaunchAgent (if any) uses `ProcessType=Background`.

Singleton and reattach:
- Agent takes `agent.sock.lock` through `local_api_transport.LocalApiServer.start` (flock,
  kernel-released on death) before binding `agent.sock` in the same private runtime dir
  as `core.sock` (`owner_arbitration.socket_path`).
- Profile ownership: today the daemon holds `owner.lock` (`owner_arbitration.claim_owner`).
  Proposed: the daemon keeps `owner.lock` (it owns the queue/room); the agent holds a new
  `cast.lock` for receivers. The agent serves only the client that presents the current
  `owner.lock` holder's pid/start-time (checked with `process_identity.matches`), so a
  second profile owner from another `XDG_RUNTIME_DIR` cannot command it.
- Daemon start: `connect agent.sock` -> `hello` -> `sessions` -> rebuild `HeadlessOwner`
  playback state from the agent snapshot (owned, not external), then `events_since(seq)`
  to replay what it missed (a finish during the bounce triggers auto-advance now). If no
  agent answers, the daemon starts one and waits up to 5 s; it never casts in-process
  after slice 5.
- `setup/fresh_start` and `startup_cleanup.cleanup_before_window` must exempt the agent's
  helpers while `agent.sock.lock` is held; only the agent runs orphan cleanup for
  `server`/`encoder`/`caster` roles (`startup_cleanup.process_kind`).

## 3. IPC contract (`sc-cast-agent/1`)

Transport: reuse `local_api_transport` unchanged: newline-delimited JSON, Unix socket in
a 0700 dir, socket 0600, peer-uid check (`peer_uid`), Windows loopback TCP plus a token
from the private endpoint file. Request/reply per connection, as `request()` does today.
Add one long-lived **subscribe** connection for events (the only new framing).

Envelope: `{"v": 1, "id": n, "cmd": str, "args": {}}` -> `{"v": 1, "id": n, "ok": bool,
"result"|"error": {...}}`. Versioning:
- `hello` returns `{proto: 1, min: 1, max: N, build, agent_pid, started_at, seq}`; the
  daemon picks the highest common version. Unknown commands -> `unknown_command`; unknown
  args ignored; fields are only added, never renamed. Breaking change = new major, with
  the agent answering both majors for one release.
- The schema lives in one leaf module `src/cast_agent_protocol.py` (no engine imports)
  imported by both sides, plus a golden JSON fixture test, so a daemon refactor cannot
  silently change the wire.

Commands (all idempotent by `op_id` supplied by the daemon; a replayed `op_id` returns
the first reply):

| cmd | args | notes |
| --- | --- | --- |
| `hello` | `proto_max`, `client_pid`, `client_start` | auth step 2 (owner check) |
| `sessions` | | list of session snapshots |
| `open` | `receiver` (spec as `receiver_ports.kind_of` accepts), `cfg` subset | binds port; no I/O for Cast until load (`CastReceiverPort` is lazy) |
| `load` | `session`, `media` path, `start`, audio/subtitle/quality options | returns `generation` and `stream_url` (INV-005) |
| `pause` / `resume` / `seek` / `set_volume` / `set_muted` | `session`, value | one in-flight mutation per session, else `busy` (INV-008) |
| `restart_at` | `session`, `position`, options | track/subtitle change, watchdog restart |
| `stop` | `session`, `send_stop` | `send_stop=false` releases helpers without touching the TV |
| `close` | `session` | `close_idle` semantics |
| `status` | `session` | last sample, position, duration, generation, helper pids |
| `events_since` | `seq` | bounded replay from the journal |
| `drain` / `exit_when_idle` | | update handoff (section 5) |

Events (subscribe): `sample` (coalesced receiver status), `loaded`, `load_failed`,
`paused`, `resumed`, `finished`, `lost`, `foreign` (receiver now shows another app),
`ended{reason}`, `helper_died`, `draining`. Each has a monotonically increasing `seq`.

Backpressure and bounds:
- Max line 64 KiB (`local_api.MAX_MESSAGE_BYTES`), read timeout `READ_TIMEOUT` (5 s), max 8 clients.
- Per-subscriber queue: `sample` events are latest-wins (coalesced, like
  `ui_dispatcher.CoalescingDispatcher`); state events go into a ring of 512 and are
  also in the on-disk journal, so a slow or absent daemon loses nothing that
  `events_since` cannot replay. A subscriber that falls past the ring gets `resync` and
  must call `sessions`.
- Receiver I/O never runs on the IPC thread: commands enqueue to the session worker and
  reply when acknowledged by the receiver or after a bounded timeout (`load`: LOAD
  settle `cast_receiver_port.LOAD_SETTLE_TIMEOUT`).

## 4. Priority, memory, watchdog, crash recovery

Priority. `process_priority` only ever lowers (FFmpeg `NICE_VALUE=10`, Windows
`BELOW_NORMAL_PRIORITY_CLASS`). Unprivileged processes cannot get negative nice or
`SCHED_FIFO/RR` (needs `CAP_SYS_NICE` or `RLIMIT_RTPRIO`), so "high priority" is
**relative**: the agent stays at default, everything else is lowered.
- Linux: agent nice 0, `IOSchedulingClass=best-effort`, `IOSchedulingPriority=0`,
  `CPUWeight=400` (only effective if the user manager delegates the cpu controller;
  UNVERIFIED), agent `OOMScoreAdjust` left at 0 (cannot be lowered unprivileged), daemon unit
  `Nice=5`, `CPUWeight=100`, `OOMScoreAdjust=200`; library indexing and loudness scans
  in the daemon at `SCHED_IDLE`/`ionice -c 3` (`process_priority.yield_current_process`
  pattern). FFmpeg in the agent: keep `lower_ffmpeg_priority` semantics but at nice 5,
  not 10, so a live encode still beats the daemon (Q4).
- Windows: agent `ABOVE_NORMAL_PRIORITY_CLASS` (no admin needed), daemon
  `BELOW_NORMAL_PRIORITY_CLASS`, FFmpeg `NORMAL`. Never `HIGH`/`REALTIME`.
- macOS: `ProcessType=Interactive` for the agent, `Background` for daemon tasks;
  `setpriority` as on Linux for FFmpeg.

Memory. Agent Python RSS target under 120 MB (no portal, library, mesh). Unit
`MemoryHigh=1G`, `MemoryMax=2G` covers the agent plus one FFmpeg transcode and the DLNA
prepare encoder; one session per receiver and a configurable session cap (default 2).
Bounded structures only: event ring 512, journal capped at 1 MiB with rotation.

Watchdog.
- Systemd `WatchdogSec=10s` with `sd_notify WATCHDOG=1` from the main loop (pure-socket
  notify, no dependency); elsewhere the daemon reads an agent heartbeat file written like
  `core_liveness.CoreLiveness` and kills/restarts a hung agent only through
  `process_identity.stop_verified`.
- Per-session: the existing `stream_watchdog.StreamWatchdog` (INV-002) runs in the
  agent, fed by agent-side samples; its single restart goes through `restart_at`.
- Helper supervision reuses `supervisor.Supervisor` (`add`, `tick`, `stop_all`) for
  the HLS server and encoder, emitting `helper_died`.

Crash recovery (agent restarted by its manager):
1. Read journal + `streamer.load_session()`; `Session.restore(state)` re-adopts only
   verified pids (`_pid_is_ours` with creation time).
2. Query the receiver once. **Resume** if it reports the exact saved `stream_url`
   (HLS, compared as the watchdog does, INV-005) or `direct_content_id` (direct), and the
   encoder or a finalised playlist (`Session.recoverable_hls`) still serves it.
3. If the receiver shows our URL but the encoder died: one `restart_at` at the last
   position (same one-restart budget as INV-002).
4. Otherwise **end cleanly**: stop our helpers, clear `session.json`, journal
   `ended{reason: "agent_restart_unrecoverable"}`. Never send STOP when the receiver
   shows foreign or unknown content (INV-003 rule). DLNA always ends (in-process file
   server), but sends STOP only if the renderer still points at our URL.
5. Crash loop: `StartLimitBurst=5/60s`; after that the daemon shows a banner, and it
   never starts casting in-process as a fallback.

## 5. Updates

- `setup/restart_scope.classify` gains a third verdict, `agent`, when any file in the
  agent's import closure (pinned by the ratchet test in section 1) changes. `none` and
  `core` never touch the agent.
- Daemon/UI updates (`core`): the daemon may restart freely while casting, because the
  agent and its helpers are outside its cgroup. `headless_restart.restart` stops
  refusing `live_cast` for `core` once slice 5 has shipped, and the updater's busy check
  (`portal_update_runner.attach_daemon` -> `owner.update_busy()`) only counts
  `bounce_safe: false` sessions and room transfers.
- Agent updates: staged but deferred. The daemon sends `exit_when_idle`; the agent
  refuses new `open`/`load` with `draining`, exits 0 when no session is live (receiver
  idle or stopped by the user), and the manager starts the new generation. No live
  migration of a session between agent versions in v1 (Q3). A security fix can request
  `drain` with a deadline; it still never stops a live cast without the user's consent.
- Rollback: if the new agent fails `hello` within 10 s, `managed_activation` recovery
  points the agent unit back at `previous` (its generation is kept by `managed_retire`).

## 6. Migration slices (each shippable and revertable)

1. **Protocol and closure, no behaviour.** `cast_agent_protocol.py` (schema, golden
   fixture) and a ratchet test for the agent import closure. Revert: delete files.
2. **Agent process with fakes only.** `cast_agent.py` serving `hello/sessions/status`
   over `local_api_transport`, own lock, journal, heartbeat. Not launched by default
   (`SMOOTHCAST_CAST_AGENT=1`). Revert: flag off.
3. **AgentReceiverPort.** A daemon-side `headless_owner.ReceiverPort` implementation over
   IPC; `receiver_ports.make_receiver_port` returns it when the flag is set. Cast HLS and
   direct only. E2E fakecast scenarios 2, 3, 5, 6 pass through the agent. Revert: flag.
4. **Launch and cgroup isolation.** Agent unit from `boot_service.enable`, Windows and
   macOS spawn paths; daemon reattach (`sessions` + `events_since`). Restart-mid-cast test
   (section 7) green. Revert: unit removed by `boot_service.disable`.
5. **Default on; bounce-safe updates.** Flag default on; `headless_restart` allows
   `core` while live; owner decision on SIGTERM semantics (Q1) applied, with
   `test_scenario8_sigterm_mid_play...` rewritten accordingly. Revert: flag default off.
6. **DLNA in the agent.** `DlnaReceiverPort`, `dlna.Session`, prepare encoders and the
   atexit hook move behind the agent. Revert: flag per receiver kind.
7. **Priority and memory.** Unit priorities, Windows classes, `process_priority`
   relative values, `MemoryHigh/Max`, `WatchdogSec`. Revert: unit text only.
8. **Agent updates.** `restart_scope` `agent` verdict, `exit_when_idle`, rollback.
9. **Cleanup.** Remove in-process casting from the daemon; `fresh_start` and
   `startup_cleanup` defer helper reaping to the agent.

## 7. Test strategy (fakecast only, no hardware)

All in the existing isolated harness: `scripts/headless_e2e.py` (`Sandbox`,
`start_service`, `wait_for_socket`, `PortalClient`, `reap`), `tests/fake_receivers.py`
(`FakeCast`, `FakeDlnaRenderer`, deterministic `advance`). Never real receivers, never GTK.

Owner release ruling (5 December 2026, #3756): physical receiver availability is
not a release or integration gate for 2.7.0. Deterministic fake receivers, isolated
synthetic streams, subprocess/IPC tests and fault injection are the required
receiver evidence. Record physical interoperability as not tested, not as a
blocking failure. Exact-SHA automated software qualification and native artifact
checks on the supported platforms remain required. Never claim an unexecuted
mock or hardware test passed.

- Unit: protocol golden fixture; idempotent `op_id`; `busy` on concurrent mutation;
  event ring coalescing and `resync`; journal replay; closure ratchet.
- Agent in-process with fakes: load/pause/seek/stop through IPC; `stop(send_stop=false)`
  sends nothing to the fake.
- **Daemon restart mid-cast keeps playing** (`tests/test_cast_agent_bounce.py`,
  integration, Linux first): start agent + daemon in a `Sandbox`; play through the
  portal to `FakeCast`; record agent pid, encoder and server pids, `stream_url`; SIGKILL
  the daemon (and separately SIGTERM it); `advance(30)`; start a new daemon. Assert:
  no STOP or new LOAD reached the fake (`FakeCast` call log); agent and helper pids
  unchanged; `stream_url` unchanged (same generation, INV-005); the fake keeps fetching
  segments across the gap; the new daemon reports the session **owned**, not external,
  with position >= the pre-kill position; a `finished` during the gap triggers
  auto-advance after reattach.
- Agent crash: SIGKILL agent mid-cast -> restarted agent resumes (receiver on our URL)
  or ends cleanly (fake switched to foreign app: no STOP sent).
- Update: `restart_scope` `core` while live -> daemon restarts, cast continues;
  `agent` while live -> deferred until idle, then new agent answers `hello`.
- DLNA: same bounce test with `FakeDlnaRenderer` after slice 6.
- Memory/priority: read back `/proc/<pid>/stat` nice and cgroup membership
  (`launch.systemd_service_cgroup`) where systemd exists; skip and record UNVERIFIED
  elsewhere. Windows/macOS paths: unit tests of spawn flags and plist text only.

## 8. Risks and open questions for the owner

Risks:
- Two processes double the failure surface; a hung agent with a live daemon looks like
  "cast stuck". Mitigation: watchdog, explicit banner, no silent in-process fallback.
- Version skew: an old agent runs for days under a new daemon. Mitigation: `hello`
  negotiation, add-only schema, golden fixture.
- Windows breakaway and macOS LaunchAgent behaviour are unverified on real hosts.
- Browser-range and growing-upload sources cannot survive a bounce in v1.
- `KillMode=mixed` or a user logout (no lingering) still kills the agent; only lingering
  or a session-independent manager avoids that.

Owner ruling, 2026-12-11 (required for 2.8.0): casting is a small headless service
that persists across rolling restarts, and an update must not wait for playback or
for an upload. Consequences:
- **Q1 is answered as proposed.** A daemon SIGTERM, stop or restart leaves the cast
  running in the agent; only an explicit stop or "Quit SmoothCast" ends it. Slice 5
  applies this and rewrites `test_scenario8_sigterm_mid_play...` accordingly.
- **Uploads must not block an update either.** Section 5 still counts room transfers
  as busy after slice 5. That is no longer sufficient: an in-flight upload must
  survive or resume across a daemon bounce without losing received bytes, and the
  updater's busy check then stops counting it. This needs its own slice and a
  bounce-mid-upload test; until it lands, transfers keep deferring the restart.

Open questions (Q2 and Q3 remain open):
- **Q1 SIGTERM semantics (answered above).** Today SIGTERM to the daemon stops the
  live cast by ruling (`headless_lifecycle.shutdown(reason='signal')`, scenario 8).
  With the agent, daemon SIGTERM/stop leaves the cast running (agent keeps it) and only
  an explicit "Quit SmoothCast" stops it.
- **Q2 Auto-advance during a bounce.** Accept a few seconds' gap (daemon replays
  `finished` and sends the next `load`), or let the daemon push a one-item "next up"
  hint so the agent advances alone? Proposed: gap in v1, hint later.
- **Q3 Agent updates while casting.** Defer until idle only (proposed), or allow a
  live handoff (new agent adopts helpers via `Session.restore`) later?
- Q4 FFmpeg priority: raise from nice 10 to 5 inside the agent so the live encode beats
  the daemon, accepting more desktop load during transcodes?
- Q5 Should the agent start at login on its own (unit enabled), or only when the daemon
  needs it?
- Q6 Session cap: one active cast per receiver, two receivers max by default?

## Local production target reservation (#8269, 2.9)

The isolated Cast worker must reserve the discovered stable Cast UUID before
receiver effects, and use the reservation's worker token as its media namespace.
The reservation is exclusive and survives worker death; PID death alone cannot
prove a TV has stopped consuming a surviving helper's stream. Only verified
idle/foreign receiver and complete helper retirement permit the original worker
to release it. Explicit orphan recovery is still required. The reservation is
local to the shared user profile, not a replacement for mesh ownership/quorum,
and is not wired to production launch yet.

## Experimental Linux service launcher (#8271, 2.9)

Automatic bootstrap fallback now defers shared-runtime repairs whenever durable
playback generation pins exist or cannot be read (#8334). Compatible immutable
managed switches remain eligible. This is a conservative runtime protection
fence, not generation-specific environments or evidence-based pin retirement.
Source-copy installers (including the clean-runtime context within them) and
experimental worker verification/pin publication now share a separate,
nonblocking runtime lock. The installer rechecks pins inside that lock before
copying and holds it through bootstrap/rollback; the worker releases the lock
only after the durable pin exists, before manager I/O. The persistent node's
lifetime source/update locks are independent of this new lock. Direct in-place
bootstrap, older installer code, orphaned subprocess recovery and evidence-based
pin removal still require qualification or further lifecycle fencing.

`setup/cast_agent_service.py` submits the existing fake-only agent to a fixed,
independent systemd user service from the exact verified managed generation.
There is no automatic boot invocation or core-child fallback. Unlike the
future production restart policy above, this prototype sets Restart=no:
a crash does not imply that surviving helpers or a receiver are idle.
Before submission the launcher durably pins that generation against retirement
(#8334). The pin survives a failed or ambiguous submission; nothing unpins it yet.
Manager submission is not readiness or continuity evidence. Production launch,
runtime lifetime pinning, native cgroup verification and recovery remain gates.

The explicit real-mode variant uses a UUID-specific transient service and socket,
pins HOME/XDG profile paths to the invoking kernel-verified core, and supplies
the reserved real worker's opt-in and target arguments. It cannot replace a
running unit or retry ambiguous submission. A separate observation must establish
readiness. The default launch remains fake-only; no automatic launch or recovery
is authorised. Native systemd and actual stream continuity remain unverified.
