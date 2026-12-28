# Mesh2 Linux installation and micronode lifecycle

Source-backed navigation reference; reviewed 5 December 2026 against develop
ae1e6313a4ac34d9835da4c1b23573152d8c2db8. This is not a native installation
or physical-LAN qualification report. [#1227](https://github.com/gmanldn/smoothcast/issues/1227)
is the approved Mesh2/v3 authority contract; its child acceptance criteria
remain authoritative. Do not infer process isolation from a Python module name.
For updates, the 5 December owner ruling #3829 supersedes earlier hosted
qualification dependencies.

## Operator journey (Linux)

Normal entry: `python3 sc.py`; explicit installer: `python3 sc.py --install`.
The launcher requires Python 3.10+. The ordinary launch selects the web
daemon, not a GTK fallback. A missing registered installation is distinct from
a first install; an existing persistent service is attach-only. Portable,
demo, boot and test paths have their own boundaries. Never silently substitute
a developer checkout for the official remote installed update.

| Stage | Current source owner | Required outcome |
| --- | --- | --- |
| Route / inspect | [sc.py](../sc.py), [install_location.py](../setup/install_location.py) | Select install/repair/attach/portable path; respect transaction locks |
| Provision | [bootstrap.py](../setup/bootstrap.py) | Python, isolated runtime, FFmpeg and media dependencies verified; no GTK requirement for web runtime |
| Install | [operator_install.py](../setup/operator_install.py), install_location.py | Verified official source, independent per-user app tree; preserve user data |
| Port consent | [lan80_install.py](../setup/lan80_install.py) | Optional root-owned fixed-function helper with only bind capability; never run Python as root |
| Boot consent | [first_install.py](../setup/first_install.py) | Explicit persistent-service choice; never infer consent from upgrade |
| Select runtime | [launch.py](../setup/launch.py), [daemon_launch.py](../src/daemon_launch.py) | Start selected runtime or attach to verified existing owner |
| Ownership | [owner_arbitration.py](../src/owner_arbitration.py), [sc_core_daemon.py](../src/sc_core_daemon.py) | Per-user local IPC singleton and profile ownership; no second executor |
| Recover | [headless_state.py](../src/headless_state.py) | Restore checkpoint only as profile owner; record prior shutdown state |
| Serve | [headless_portal.py](../src/headless_portal.py), [headless_portal_room.py](../src/headless_portal_room.py) | Bind HTTP, start links/library/serving/presence/mesh; attach updater and MPRIS |
| Report | daemon_launch.py, [lan_entry_check.py](../src/lan_entry_check.py) | Publish private endpoint and exact loaded build; verify entry URL before preferring it |
| Maintain | [headless_mesh.py](../src/headless_mesh.py), [headless_discovery.py](../src/headless_discovery.py) | Refresh network and receiver observations independently of browser |

Default application root is typically ~/.local/opt/smoothcast. Persistent
state uses XDG paths (see [INSTALL_STATE](INSTALL_STATE.md)); app generations,
cache and persistent state are separate lifetimes. Do not remove user data
during repair or update. The installed source revision and loaded revision
are distinct; version strings alone do not prove freshness.

## Current process topology versus target

Current: the windowless `sc_core_daemon.py` is an OS process, with a private
local API and a local owner scheduler. It also hosts the portal, its mesh
integration and supporting Python services. `sc_core.py` is an in-process
observer/liveness service, not an independent quorum-backed room authority.
The launcher can exit after attaching or starting; a browser is a client.
FFmpeg and other helpers may have independent OS process lifetimes. Under
opt-in Linux boot management, the foreground service wrapper supervises its
child; see [daemon_service.py](../src/daemon_service.py).

Target: one independently supervised per-user coordinator, surviving portal
and media-worker restarts, with a nonblocking control loop and durable room
authority. Do not create a second discovery protocol, room queue or receiver
owner to reach this target. #1232 owns the extraction and integration.

### Logical service inventory

The table is a navigation and ownership map, not a claim that each item is a
standalone process or independently restartable today.

| Logical service | Source | Ownership / failure boundary |
| --- | --- | --- |
| Launcher / installer | sc.py, setup/bootstrap.py | Operator transaction; not a room authority |
| Local daemon / IPC | src/sc_core_daemon.py, src/local_api_transport.py | Exclusive local owner; authenticated private API |
| Lifecycle / tasks | src/supervisor.py, src/task_runtime.py | Bounded health/stop/retry and scoped work; verify actual adoption |
| House observer | src/sc_core.py | Read-only snapshot, liveness; never controls receiver |
| Portal / presence | src/headless_portal.py, src/room_presence.py, src/entry_name.py | HTTP, clients, mDNS and entry claim; not quorum authority |
| Discovery | src/headless_discovery.py, src/device_discovery_core.py | Cast/DLNA catalogue; observe without changing receiver ownership |
| Mesh transport | src/mesh_service.py, src/mesh_udp.py, src/mesh_rpc.py | Bounded membership and RPC; not bulk media |
| Mesh inventory | src/mesh_membership.py, src/mesh_state.py, src/mesh_sync.py | Per-node single writer, replicated observations |
| Advisory primary | src/mesh_roles.py | Entry/display hint; no authority to mutate other nodes |
| Room authority | src/mesh_authority.py, src/mesh_vote_protocol.py | Negotiated contract and voting foundations; production integration requires journal and fences |
| Receiver / queue | src/headless_owner.py, src/room_service.py | Local owner and queue; distributed authority remains separate |
| Media workers | src/encoder_supervised.py, src/headless_links.py, src/headless_library.py | Encoding, acquisition, indexing; yield to control and playback |
| Peer media | src/mesh_library.py, src/mesh_files.py | Scoped library and byte transfer, not room consensus |
| Updates | setup/installed_update.py, src/portal_update_runner.py | Stage, qualify locally, activate with ownership and rollback fences |
| Diagnostics | src/install_store.py, src/boot_telemetry.py, src/daemon_telemetry.py | Bounded local facts; no customer dependency on private runner |

## LAN entry and receiver recovery

Automatic portal preference is TCP 666, not a guarantee of a particular
bound port. The portless URL http://smoothcast.local/ requires native mDNS
resolution and a working port-80 entry listener. The Linux helper supports
80 and 666–675 with explicit administrative consent. Do not kill unrelated
listeners or weaken the OS security boundary to claim a name. Explicit room
address and numeric address remain valid fallbacks. A redirect is not proof
of readiness unless its destination and loaded identity are verified.

The current headless discovery catalogue uses a 30-second stale threshold,
5-second scheduler, at most one scan and one queued follow-up, and 90-second
empty-result grace. Mesh publication is on a one-second cadence; address
change stability is 10 seconds with a 60-second mesh restart gap. These are
implementation constants, not measured recovery SLOs. Test interface changes
and distinguish stale data from genuinely departed receivers.

See [LAN_PORTAL](LAN_PORTAL.md), [MESH_LAN_SMOKE](MESH_LAN_SMOKE.md) and
[MESH_DESIGN](MESH_DESIGN.md). Portless acceptance requires the real homepage
from both installer host and a second LAN client, not just a loopback test.

## Mesh2 authority, control and data lanes

Inventory remains leaderless, with one writer per node record. Discovery,
heartbeats, mDNS entry ownership and advisory primary selection confer no
room write permission. In Mesh2 the pnode is the sole authoritative room
writer in a term; eligible cnodes vote, subscribe and execute delegated work
only under the relevant fence. Browser clients never vote.

The control lane carries small bounded heartbeat, command, election and
receipt messages; media bytes use the separate data lane. Heavy workers
must not block coordination or active playback. Direct authorised source
routes are preferred over compulsory pnode relaying. Distinguish pending,
durably committed, dispatched and receiver-confirmed actions.
See [MESH_AUTHORITY](MESH_AUTHORITY.md), [MESH_PROTOCOL](MESH_PROTOCOL.md)
and #1227. A majority of the committed voting configuration is required;
two voters cannot safely promote after partition without an approved witness
or explicitly fenced recovery. A returning leader reconciles as cnode.

Targets from #1227: p95 visible pending acknowledgement <50 ms, control
delivery <100 ms, p95 committed state convergence <250 ms; proposed
post-detection election/recovery p95 <2 s. None is certified here. Test
2/5/20 nodes with concurrent bulk work and partition separately.

## Process identity and restart policy

[src/process_identity.py](../src/process_identity.py) defines
SMOOTHCAST_PROCESS_ROLE, SMOOTHCAST_PROCESS_INSTANCE and
SMOOTHCAST_PROCESS_COHORT. Recognised roles at review: core, server, encoder,
caster, monitor, local, probe. Tags correlate; they do not authorise signals.
Verify OS process identity, creation time, argv, account and expected role
before terminating a restored PID. Fail closed on uncertainty.

Target registry contract for #1232 and related work: stable service ID,
lifecycle owner, process/cohort identity where applicable, dependencies,
readiness probe, resource budget, restart/backoff policy and explicit stop
conditions. A failed probe should not bounce unrelated healthy work.
Encoder failure targets the session; discovery failure targets its catalogue;
portal or entry failure should not stop the coordinator. A coordinator restart
requires durable recovery and authority revalidation. These are desired
boundaries, not proof of already implemented selective restart.
Explicit clean start is an operator transaction, not a blanket kill.

## Updates and readiness

The official develop tip is the installed-update source (#3829). Do not read
test or wait for hosted qualification in the installed updater; local
integrity, forward ancestry, runtime health, ownership and rollback remain
mandatory. Test remains CI-owned staging for owner-reviewed main integration.
Persistent service-owned transactions and native consecutive-update proof are
tracked in #3788, #579 and #1245. Do not claim unattended or zero-downtime
updates merely because a staging helper exists.

Startup reporting should distinguish selected/installed/running/staged
revision, process health, actual LAN entry verification, receiver scan age,
mesh membership and authority. Report degraded/unknown explicitly.
Local telemetry must work independently of private runner access; export
is separate, opt-in and redacted ([TELEMETRY](TELEMETRY.md)).

## Acceptance remaining (not executed by this documentation review)

- Fresh public-only Linux install, no credentials or private services;
  dependencies and source verified, no GTK launch; declined consent supported.
- Repeat launch attaches to the exact owner; stale tagged helpers recovered
  without killing unrelated processes or discarding user state.
- Native portless homepage and actual receiver rediscovery from two LAN
  devices; interface change, occupied port, multicast failure and recovery.
- Controlled portal/worker restart with coordinator and active playback
  surviving where the media route permits; measure actual isolation.
- Quorum election, durable replay, receiver fencing and mixed-version
  compatibility; minority visible and read-only; no duplicate side effects.
- Consecutive managed updates, rollback, boot-before-login opt-in and
  playback-aware drain. Cross-platform and physical acceptance remain open.

Do not close Mesh2 based on documentation or simulated tests alone.
