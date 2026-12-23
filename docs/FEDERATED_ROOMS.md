# Federated Rooms — owner-approved 2.9 design

Owner approval 19 December 2026: #8442. Implementation contract #8443;
gateway #8444, reachability #8445, Settings #8446, federation #8447,
qualification #8448. This document specifies intended behaviour, not a claim
that WAN access is implemented or qualified. Existing LAN-only behaviour and
2.8 scope remain unchanged. See [LAN portal threat model](PORTAL_THREAT_MODEL.md).

## User contract

Settings > Room > Global access on an opted-in persistent node (pnode).
Default off, including upgrade, import and missing/corrupt configuration.
Show room name, masked/revealable eight-digit PIN, regenerate, QR, copy link,
joined sites/devices, revoke and close. Use shared green/blue-outline button
tokens; state labels Off, Preparing, Reachable, Blocked and Unverified.
Only report Reachable after independent off-LAN identity verification.
Native guests and remote pnodes follow an invitation to the exact endpoint and
enter room name and PIN. An ordinary browser can join only when a trusted HTTPS
endpoint exists; otherwise explain the native SmoothCast join requirement.
Never tell users to ignore a certificate warning.

## Boundary and roles

One logical room, several sites, each with its own local discovery and local
receivers. The owner pnode is admission authority; a remote pnode is an enrolled
site gateway, not another owner. No arbitrary IP routing, LAN proxy, multicast
bridging or implicit access to all remote files. Overlapping subnets and
identical machine/receiver display names are normal.

| Capability | Unenrolled | Guest | Site gateway | Owner (local) |
| --- | --- | --- | --- | --- |
| Enrolment exchange | Bounded | No | No | Issue invitation |
| Shared room read/control and authorised shared media | No | Yes | Yes | Yes |
| Advertise own explicitly shared site inventory/receivers | No | No | Yes | Yes |
| Revoke participants, rotate PIN, enable/disable WAN | No | No | No | Yes |
| OS shell, arbitrary forwarding, host files, updater | No | No | No | Not through WAN |

Guest parity applies to admitted shared-room controls (#7615), not host
moderation, private libraries or administrative endpoints. Authorization is
checked at dispatch for every operation, not only during connection setup.
Site gateway identity cannot impersonate a local owner or other site.
No WAN request may enter a LAN listener by pretending to be localhost or
using an unauthenticated source-address/forwarded-header exception.

## Transport and endpoint discovery

- Exactly TCP 6666, dedicated least-privileged SmoothCast ingress, separate
  process/identity from playback and system sshd. Never expose the existing
  LAN portal, raw mesh, media server, updater, SSH shell or admin interface.
- Native protocol: standard SSHv2, maintained library, modern algorithms,
  host key pinned to trusted invitation, client keys for enrolled peers.
  Permit only an explicit SmoothCast federation subsystem and bounded
  enrolment; deny shell, exec, PTY, SFTP, agent/X11 forwarding and every
  unrestricted direct/reverse TCP forwarding channel. No custom cryptography.
- Browser protocol: HTTPS/WSS on the same ingress when a valid publicly
  trusted certificate and matching DNS endpoint are provisioned. Prefer a
  bounded first-byte discriminator (native client emits SSH identification
  promptly; TLS ClientHello for browsers), strict protocol dispatch, handshake
  deadlines and no fallback on malformed data. Separate backend sockets are
  private. No general-purpose proxy, no cleartext HTTP, no self-signed bypass.
  If valid HTTPS is unavailable, native join only; no unsolicited DNS,
  certificate, public relay or rendezvous service. HTTPS provisioning is an
  implementation/qualification prerequisite for advertised browser join.
- Native invite: versioned smoothcast://join URI with percent-encoded room
  display name, stable room ID, endpoint host, port 6666 and SSH host-key
  SHA-256 fingerprint. Reject duplicate/unknown critical parameters, malformed
  hosts, userinfo, alternate schemes/ports and unsupported versions. Native
  app must treat URI fields as data, never shell arguments. The native v1
  wire format is `smoothcast://join?v=1&room_id=<id>&name=<name>&host=<host>&port=6666&fingerprint=<fingerprint>`
  with canonical percent-encoding for values, no fragments or extra fields.
  `federation_invite.py` owns the codec and public-only egress check. Parsing
  does not establish trust or resolve DNS. Transport must dial a checked
  numeric address without re-resolving and verify the SSH fingerprint before
  sending any credential. Browser invite:
  https://<certified-host>:6666/join with room identity/name, no PIN in URL.
  Fingerprint must be delivered via trusted owner channel; an untrusted invite
  cannot establish owner identity. QR encodes the same invitation; PIN entered
  separately. No public room-name directory. Optional full secret invite is
  deferred until its secure handling is reviewed, not a default.
- Direct endpoint is public routable address or an approved DNS name.
  Invitation shows if it is stale; public IP change requires refresh or
  approved DNS update. A room name alone does not identify an endpoint.

## Enrolment and identity

Stable random 128-bit room, site and node IDs; display names are not identities.
Generate PIN with CSPRNG uniform over 00000000–99999999, retaining leading
zeroes. Room name matches the canonical displayed name exactly; PIN is
eight ASCII decimal digits, not an integer. Compare secrets in constant
time. Require both on the encrypted, host-authenticated enrolment channel.
Use an established SSH authentication mechanism and bind the admission to
proof of possession of the enrolling device's fresh public key. No access to
room data or federation subsystem before admission. Browser uses secure,
HttpOnly, SameSite session cookie with server-side revocable identity, CSRF
and strict Host/Origin; session issuance only after successful enrolment.
PIN is not a long-term SSH password or a bearer session credential.
Only owner can admit a site role; guests cannot elevate themselves.

PIN stored protected by platform credential storage or a keyed verifier whose
key is protected separately from ordinary room configuration. Do not expose
PIN or private keys to telemetry, diagnostics, logs, URLs, crash reports or
remote peers; show PIN only on local owner setup. Pass every
federation diagnostic string through `federation_redact.redact`. A PIN has 26.6 bits of
entropy; throttle before expensive verification or allocation. Initial
conservative defaults: 5 attempts per source per minute (bounded source table),
30 per room per 10 minutes, and bounded global concurrent unauthenticated
handshakes. Use monotonic deadlines, bounded expiry and shared room-wide
budget at the admitting pnode; no unlimited reset on reconnect or source IP
rotation. The shared `EnrolmentBudget` reserves attempts atomically before
credential verification and keeps at most 30 events per room, normalising
IPv4-mapped IPv6 addresses. Keep it across connection and PIN changes. Restart
protection must be implemented and verified before WAN activation.
`HandshakeSlots` provides a separate bounded admission policy: at most 16
unauthenticated connections globally and four per canonical socket peer,
with a 10-second monotonic deadline. Acquire before negotiation or worker
creation; timed-out slots remain charged until actual socket teardown.
Authenticated handoff must reserve bounded session capacity before releasing
the slot. A clock fault fences the instance until supervised recovery.
The SSH/TLS accept loop, timeout cancellation and handoff still need wiring
and end-to-end verification before WAN activation. Return a generic rejection for name/PIN
mismatch. Record aggregate
failures without secrets; show owner useful denial-of-service status.
`PinGate` implements the in-memory verification lifecycle: the local owner
receives a generated PIN once, while a process-local random HMAC key and
fixed-size verifier are retained. Exact room name and PIN are checked only
within the shared attempt budget. Pending success carries a local generation;
it is not a credential, cannot be accepted from a peer, and must be bound to
transport identity and device-key proof. Credential issuance must serialize
with rotation/close, and restart protection and owner-side protected PIN
storage/reveal remain required before enabling ingress.
Initial PIN expires after 24 hours or rotation; rotation invalidates
outstanding enrolments but not previously admitted devices; revoke or close
to invalidate existing credentials/sessions. Owner can explicitly revoke
each site/device immediately. Re-enrolment required after close/reopen;
do not resurrect stale sessions or mappings from a cloned config.

`RoomMembership` owns the PIN gate and membership under one room-local
lock. The transport must verify device-key possession before providing the
32-byte SHA-256 key fingerprint; an untrusted peer cannot supply a proof
flag or membership handle. Admission is always as a guest; only a local
owner may approve a site. Approval replaces the local handle, requiring
fresh authentication for elevated privileges. Every dispatch checks the
current handle by object identity and the role capability table. Revocation
blocks the same key until close/reopen, even across PIN rotation. The
initial cap is 256 distinct admitted keys per open-room lifetime, counting
revoked keys; reopening clears this ledger but requires new enrolment.
Rotate the PIN when excluding someone who may know it: revoking a key does
not prevent the holder creating another key. Closing clears all handles
and retains the attempt budget. These in-memory policies are not a live
authentication service. Session cancellation, key proof, scoped site
identity binding, restart protection and fencing of queued operations must
be implemented by the gateway before exposure.

## Network lifecycle

Off -> Preparing -> Reachable or Blocked/Unverified -> Off. Runtime enable
requires explicit owner consent, pnode eligibility, current room identity,
approved gateway and qualification policy; corrupted state fails closed.
Bind and verify local gateway readiness before requesting any mapping.
Check availability of exact external TCP 6666; never steal existing listener
or mapping. Try UPnP IGD, PCP then NAT-PMP as supported by selected gateway.
Apply only an owned, narrowly scoped firewall rule for the gateway; request
platform elevation transparently if required. No firewall disable, DMZ,
router admin credentials, extra public ports or arbitrary rule edits.
Lease mappings for bounded duration, persist ownership/target/expiry, renew
with bounded backoff, reconcile router and address changes. Recheck ownership
before removal; clean only our mappings/rules, stop new sessions and revoke
WAN admission on close; crash recovery and lease expiry cover interruption.
Independent off-LAN challenge verifies expected cryptographic identity.
A successful router response or hairpin test is insufficient. If there is no
approved external observer, show Unverified; if direct route fails (CGNAT,
double NAT, unsupported firewall, port conflict), show specific remedy.
Do not activate a relay or share network information with an unapproved
external service. Keep LAN playback and discovery operating independently.

## Federation protocol v1

Version negotiation before application frames; refuse unsupported major
versions, unknown operations and malformed/oversized frames. Use bounded
length-prefixed messages or the equivalent bounded WSS framing; typed
schemas, never arbitrary method/path/URL forwarding. A message carries
protocol version, room ID, authenticated origin site/node, operation ID,
authority epoch and payload; bind origin to credential, not caller claims.

The native request codec (`federation_wire.py`) starts with a four-byte
unsigned big-endian body length, then strict UTF-8 JSON. The initial request
limit is 4096 bytes and the total header/body deadline is five seconds.
A hello object has exactly `type: "hello"`, `min` and `max` integer version
fields. The reader selects version 1 only when offered. The initial
`room.snapshot` request has exactly `type`, `v`, `room_id`, `site_id`,
`node_id`, `operation_id`, `authority_epoch`, and an empty `payload`
object. IDs are 32 lowercase hexadecimal characters; the epoch is a
nonnegative signed-64-bit-range integer. The reader binds all three
identity fields to the already authenticated transport identity. Unknown
operations/fields, duplicate JSON keys, noninteger numeric values, invalid
lengths and malformed input are rejected. Any protocol failure fences the
reader and requires transport teardown; it never resynchronizes untrusted
bytes. This slice reads scoped requests only: no snapshot data is served,
no authorization/epoch decision is delegated to the parser, and no
mutation, generic RPC or listener is introduced. The actual encrypted
gateway must send the selected version, check membership capabilities at
dispatch, implement bounded replies, and close failed channels.
RPC families: room snapshot and ordered events; shared queue/control;
site-scoped receiver inventory; authorised media/range capability; membership
and revocation notices from authority. Explicit allowlist per role; default
deny unknown or unmapped operations. No raw file paths or arbitrary URLs.
Use existing committed-room authority semantics, stable idempotent operation
IDs and monotonic cast target ownership. Deduplicate and reject stale epochs,
never double-apply LOAD/STOP on reconnect, and never allow partitioned
sites to fabricate global authority. Reconcile snapshots and missed events
after reconnect; isolated local playback can continue; shared mutations
requiring unavailable authority must be refused or marked pending, never
reported committed. Backpressure on per-peer queues and streams; bounded
timeouts, retries, memory, bytes and handshake resources; measure budgets
before WAN enablement. No unrequested remote library sharing or cast targets.
Capability-bound media reads validate room, identity, object, expiry and range
on every access. Prevent SSRF and private-address pivoting.

## Verification and release gate

Ring1: fail-closed policy, role/capability and PIN invariants, strict parser,
redaction, replay and finite state/lease transitions; preserve existing
tests/test_lan_guard.py and portal security tests.
Ring2: isolated virtual routers and multiple simulated LANs (overlapping
subnets), real protocol loopback, browser joins, fault schedules, revocation,
CGNAT, foreign mapping, stale IP, partitions, concurrent updates and local
playback. No real router, firewall, receiver or user installation in tests.
Ring3: exact-SHA full snapshot qualification plus separately consented native
firewall and off-LAN checks on supported platforms. Mandatory threat model
review, browser certificate verification if supported and independent
reachability evidence. This design alone does not enable a public listener.
No 2.8 release changes, no independent merge or release promotion.
