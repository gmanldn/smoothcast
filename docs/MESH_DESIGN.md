# SmoothCast mesh — design

This page covers per-node inventory and discovery under #352. The
[implementation table](#implementation-status) records the deployed layers;
the original M1–M12 sketches below describe their design. SmoothCast 3.0.0
room coordination follows the [approved architecture in #1227](https://github.com/gmanldn/smoothcast/issues/1227)
and the [room authority wire contract](MESH_AUTHORITY.md).

> **Trust model update (21 Nov 2026).** [VISION.md](VISION.md#trust-model-the-trusted-home-lan)
> adopts a *trusted home LAN*: nodes on the LAN join the mesh automatically and
> web clients need no PIN. Principle 2 and "Security tiers" below predate that
> decision. Keep their bounds, validation and identity pinning (to detect
> duplicate or confused nodes) but treat explicit pairing and PIN tiers as
> optional, off-by-default settings when implementing M1–M12.

## Implementation status

| Layer | Module | State |
| --- | --- | --- |
| Wire model | `src/mesh_model.py` | done (#394) |
| Ports + simulator | `src/mesh_ports.py`, `tests/mesh_sim.py` | done (#395) |
| Presence beacon, UDP transport | `src/mesh_beacon.py`, `src/mesh_udp.py` | done (#396) |
| Membership, RPC router | `src/mesh_membership.py`, `src/mesh_rpc.py` | done (#397) |
| Replication, view | `src/mesh_state.py`, `src/mesh_sync.py` | done (#398) |
| Legacy advisory default, target visibility | `src/mesh_roles.py`, `src/mesh_visibility.py` | done (#399, #400); advisory only, grants no room authority |
| Cache, web clients and live feed | `src/mesh_cache.py`, `src/mesh_clients.py`, `src/portal_mesh_http.py` | done (#401, #402) |
| Abuse resistance | `src/mesh_policy.py`, `docs/MESH_SECURITY.md` | done (#404) |
| Runtime, HTTP request channel, app hook | `src/mesh_service.py`, `src/mesh_http.py`, `src/cast_mesh.py` | done (#405), **on by default on a private LAN** (VISION trusted home LAN) |
| In-process mesh observer | `src/sc_core.py` | Publishes a bounded house snapshot |
| Independent coordinator daemon | [#1232](https://github.com/gmanldn/smoothcast/issues/1232) | Planned for 3.0.0 |
| Network UI (desktop popover + browser card) | `src/mesh_view_model.py`, `src/mesh_ui.py`, `src/portal_mesh_panel.py` | done (#403) |

Deviations from the sketch below, decided while implementing: indirect probes are
*witness* probes (a helper vouches from beats it heard first-hand, because the
request handler is synchronous); membership grants direct evidence from the node
itself the power to revive a timed-out node (partition heal), while second-hand
claims cannot; record sections are not delta-encoded (records are capped at
16 KiB), but sync replies are chunked under 100 KiB.

## Goal

Every SmoothCast **full node** (the desktop app) continuously knows, within a
second or two, about every other full node, every connected web client and
every Cast/DLNA/browser target that any node can see, plus who can reach what.
The picture evolves live as devices join, leave, sleep or change network, and
it never interrupts playback.

Each node owns its own inventory records. Peers replicate them and derive
visibility from local membership observations. A room's queue and playback
coordination have a separate ownership and recovery contract.

## Design principles

1. **Leaderless inventory, single writer per record.** Nodes gossip their own
   records and reconcile replicas after reconnecting. A membership view can
   suggest room defaults. Room authority requires the separate control plane.

2. **Discovery is a hint; the trusted home LAN is the boundary.** Beacons and mDNS
   carry identity and capabilities only. A compatible SmoothCast node on the LAN
   joins the mesh automatically (setting
   *Join other SmoothCast computers automatically*, default on). Identity is still pinned on first sight
   (`known_nodes.json`, #418) so a duplicate or replaced node is detected and
   kept out of the data merge until a person accepts it.
3. **Observation never acts.** Watching the network may read passive status. It
   never sends commands to a receiver, never changes ownership and never
   restarts a session (#352).
4. **Events first, reconciliation second.** Push on change (coalesced) for speed;
   periodic randomised pull repairs anything lost.
5. **Everything bounded.** Records, peers, targets, events, bytes per second,
   threads and cache rows have hard caps with defined overflow behaviour.
6. **GTK-free and clock-injectable.** The mesh core imports no `gi`, takes a
   clock and a network interface, and is tested in a deterministic simulator.
7. **Measure it.** Convergence, failure-detection and bandwidth budgets are
   asserted in CI (#206).

## Layers

```
 UI (GTK desktop, browser Network panel)             M10
 ───────────────────────────────────────────────────
 MeshView: immutable snapshots + coalesced events    M5/M9
 ───────────────────────────────────────────────────
 Replication: delta-state anti-entropy               M5
 Visibility: targets seen, edges, candidates         M7
 Roles: advisory room default                           M6
 ───────────────────────────────────────────────────
 Membership + failure detector (SWIM-style)          M4
 ───────────────────────────────────────────────────
 Presence beacon (UDP multicast) + mDNS + seeds      M3
 Pinned HTTPS sync channel (paired)                  #358
 ───────────────────────────────────────────────────
 Wire model, validation, bounds                      M1
 Cache (SQLite)  M8     Security tiers  M11     Runtime/ops  M12
 Simulator + SLO harness                             M2
```

## Identity

| Field | Meaning |
| --- | --- |
| `node_id` | 128-bit random, persisted. Durable identity. Cloned configs are detected (two live nodes, same id, different `boot_id`) and one regenerates. |
| `boot_id` | Random per process start. Distinguishes a restart from a stale record. |
| `incarnation` | Counter per boot that the node itself raises to refute a false suspicion. |
| `started_at` | Wall-clock start, informational only. Never compared across machines. |
| `rev` | Monotonic revision of the node's own record for this `boot_id`. |

Endpoints (address, port) are **attributes**, not identity: a node can change
interface or IP without becoming a new node.

## Records (single-writer)

Each node owns exactly one `NodeRecord` and is the only writer of it:

- `node`: name, version, protocol versions, capabilities (`room`, `source`,
  `screens`, `receiver`, ...), interfaces summary (count only), room URL.
- `targets_seen[]`: for each Cast/DLNA/browser target this node currently sees:
  stable target id (Cast UUID / DLNA UDN / screen id), kind, friendly name, model,
  format capabilities, state (`ready`, `busy`, `stale`, `unreachable`),
  `last_seen_ms_ago`, optional advisory `owner` (node/room currently using it).
- `clients[]`: aggregate of web clients attached to this node: opaque client id,
  role (`controller`, `screen`, `speaker`), capability flags and connection age.
  Display names are shared only with paired nodes.
- `sources[]`: counts and capability summaries of media this node has *opted in*
  to share. Never paths or titles unless the peer is authorised for them.
- `edges[]`: outgoing reachability measurements (`node` or `target` id, last OK,
  round trip, failure reason). Bounded; oldest dropped.

Every record has hard size limits (default 16 KiB; mesh total 512 KiB) and a
canonical encoding so digests are stable.

## Fast presence

- **Join burst.** On start (and on wake or interface change) a node sends a
  multicast `HELLO` at 0, 100, 300, 700 and 1500 ms, then listens. Nodes that hear
  it reply unicast with `WELCOME` (their digest). Both sides then pull deltas.
  Target: new node visible everywhere in **under 1 s typically, 3 s at p99** on an
  uncongested LAN.
- **Heartbeat.** One jittered multicast beacon per second per node carrying
  `(node_id, boot_id, incarnation, rev, port)`. A beacon whose `rev` is ahead of
  the local copy triggers an immediate pull, so changes propagate in one round
  trip rather than waiting for the periodic repair.
- **Goodbye.** A clean shutdown multicasts `GOODBYE`, removing the node in
  under 500 ms. Crashes and power loss are caught by the failure detector.
- **mDNS and seeds.** The existing DNS-SD record stays as bootstrap and for
  networks that block custom multicast. A user may add a seed address; peers
  also gossip their peer lists, so one reachable node reveals the rest even when
  multicast does not work.

## Membership and failure detection

SWIM-style, tuned for a LAN of at most a few dozen nodes:

- `alive` → `suspect` after 3 missed beats (about 3 s) and a failed unicast
  probe; indirect probes via up to 3 other nodes avoid false positives from one
  bad link.
- `suspect` → `dead` after a further 3 s without refutation. A node refutes by
  raising its `incarnation`.
- `dead` records are kept as tombstones (60 s) so a delayed gossip message cannot
  resurrect them; a higher `boot_id`/`incarnation` does.
- Sleep/wake and large monotonic-clock jumps trigger a join burst and an
  incarnation bump instead of mass suspicion.
- Partitions heal by merging records per owner; no data is lost because each
  record has one writer.

## Replication

Scuttlebutt-style delta state. Digest = `{node_id: (boot_id, rev)}`. Two nodes
exchange digests and send only newer records (or per-section deltas when a
record is large). Pushes are coalesced to 50–100 ms; each node also pulls from
one random peer every 5–10 s to repair losses. Transport: pinned HTTPS for paired
peers; unpaired peers receive only the public identity tier (see Security).

## Legacy advisory primary

The legacy advisory primary is `min(started_order)` over `alive` full nodes, where
`started_order = (boot_epoch, node_id)` and `boot_epoch` is each node's own
announced start time. This is a legacy inventory-era entry and display hint,
not a room election or a source of room authority. Each node remains the sole
writer of its own inventory record; peer replication and reconciliation do not
give the advisory primary write access to another node's record or shared room
state. Because only the order of announced values is compared, clock skew
between machines affects only *which* node is first, never correctness.
Hysteresis (a node must be alive for 5 s before it can displace or be displaced)
prevents flapping.

The primary:

- is the default room offered to a guest who opens the mesh entry address;
- names the mesh and breaks ties for advisory fields (`owner` display);
- owns **nothing else**: it does not own other nodes' rooms, queues, receivers or
  media. Handover on loss is automatic and silent; existing rooms continue.

## Planned room authority compatibility matrix in SmoothCast 3.0.0

Each full node runs a per-user coordinator independently of desktop, portal
and media workers. The pnode orders shared queue and playback commands for its
room and leadership term. Cnodes submit commands, subscribe to committed
state, and may serve permitted media directly. Only the assigned executor
controls the receiver, under a fenced ownership lease.

| Participant | Discover | Observe room state | Negotiate `mesh.room.authority.v1` | Vote | Submit intent | Commit shared mutation | Execute delegated receiver actions |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Legacy or authority-incompatible node | Inventory | Legacy views via existing interfaces | No | — | No | No | No |
| Browser client | Via its host | Authorized feed | No direct peer capability | — | Via authenticated host | No | No |
| Compatible full node outside the voting configuration | Inventory | Authorized feed | Yes | — | Via coordinator | No | Only with a valid executor lease |
| Compatible cnode in the committed voting configuration | Inventory | Authorized feed | Yes | Eligible vote | Via coordinator | No | Only with a valid executor lease |
| Eligible pnode in the current term | Inventory | Authorized feed | Yes | Eligible vote | Via coordinator | With quorum | Only with a valid executor lease |

The table describes the planned behavior after integration. Discovery and
observation continue during mixed-version rollout. Compatible full nodes must
both negotiate the capability; a browser uses its authenticated host and is
not a voting peer. Submitting intent is not a committed mutation, and neither
the coordinator role nor a vote alone authorizes receiver execution. Each
commit requires the configured quorum and each delegated action requires a
valid executor lease. Membership, heartbeats and the legacy advisory default
confer no voting, write or execution rights. Activation depends on durable
ordering, safe elections and receiver fencing. Deploy and negotiate the new
lane before routing production mutations through it. A room has only one
authoritative writer in a term.

During a partition, a minority stays visible and read-only for shared state.
Current playback may continue while its owner and media route remain safe.
Promotion requires a quorum of the committed voting configuration and an
eligible, up-to-date successor. If two configured voters lose contact,
promotion needs a safe witness or explicit fenced recovery. A returning
coordinator rejoins as a cnode, recovers committed state and receipts, and
revalidates receiver ownership before becoming eligible again.

## Target visibility

Each node publishes what it sees; every node derives a **visibility matrix**
(target × node) with freshness. A target seen by several nodes is one entry with
the list of nodes that can reach it. Peer-reported facts are *candidates*: the
route chosen for a play request verifies reachability and capability itself
before any command is sent (#352, #355, #356).

## Web clients

Browsers attach to one node (their room host). That node aggregates its clients
into its record, so every full node sees "who is connected where". Browsers
receive the mesh through the authenticated room event channel (#316): a snapshot
on connect, then versioned deltas, with a full snapshot on any gap. A browser
screen registered with a node is advertised as a target by that node, and
commands are routed through it.

## Persistent cache

A bounded SQLite cache stores last-known peers and target metadata so the UI
shows the whole home instantly at start (as *last seen* until confirmed live),
and route decisions have history. Never stored: PINs, cookies, media paths,
titles. TTLs: peers 7 days, targets 30 days. **Forget network** wipes it.

## Security tiers

| Tier | Who | Gets |
| --- | --- | --- |
| Public (beacon) | any LAN device | node id, protocol version, capability names (as today) |
| Mesh member | any compatible SmoothCast node on the LAN (automatic; identity pinned) | full records, edges, client summaries, scoped media offers |
| Web client | any LAN browser | room-scoped snapshot only (their host's view); a PIN is an optional setting |

All inputs are size-bounded and rate-limited; unknown versions are ignored;
beacons are never trusted for anything beyond "go and ask over the right tier".

## Budgets (asserted in tests)

| Metric | Budget |
| --- | --- |
| Join → visible on all nodes | ≤ 1 s typical, ≤ 3 s p99 |
| Clean leave → removed | ≤ 500 ms |
| Silent loss → `dead` | ≤ 6–7 s |
| Target appears → visible to nodes and open browsers | ≤ 3 s |
| Steady-state traffic | ≤ 2 KB/s per node at 20 nodes (egress: bytes the node sends, a multicast counted once; ingress is reported separately) |
| Idle CPU | < 1 % of one core |
| Memory | ≤ 8 MiB mesh state |

## Ticket map

| Id | Ticket |
| --- | --- |
| M1 (#394) | Wire model, validation and bounds |
| M2 (#395) | Deterministic simulator and SLO harness |
| M3 (#396) | Presence beacon and join burst |
| M4 (#397) | Membership and failure detector |
| M5 (#398) | Delta-state replication and MeshView |
| M6 (#399) | Primary media node succession |
| M7 (#400) | Target visibility and reachability edges |
| M8 (#401) | Persistent metadata cache |
| M9 (#402) | Web client presence and live mesh push |
| M10 (#403) | Mesh UI, desktop and browser |
| M11 (#404) | Security tiers and abuse resistance |
| M12 (#405) | Runtime integration, diagnostics and kill switch |

Suggested order: M1 and M2 first (model and simulator), then M3 → M4 → M5, then
M6–M9 in parallel, M11 reviewing each, M10 and M12 last.
