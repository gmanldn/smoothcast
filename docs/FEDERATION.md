# Federated rooms: WAN trust boundary and contract (#8443)

Status: design contract for epic #8442, release 2.9. **Nothing here is enabled.** Default stays LAN-only.
The executable half is `src/federation_contract.py` (inert, imported by nothing) and
`tests/test_federation_contract.py`. Every downstream ticket (#8444, #8445, #8446, #8447, #8448) must cite this file.

## 1. Trust-model amendment (narrow)

[VISION.md](VISION.md) guard 1 (never reachable from outside the home, no router ports) and #417 stay in force for
the portal, media listeners, mDNS/SSDP, admin, updater and the OS SSH service. The owner has authorised one
exception: an opt-in **federation gateway on TCP 6666**, nothing else. The exception is per node, per owner action,
reversible, and absent unless the owner turns on "Open room to internet" on a persistent node (pnode).

## 2. Identities

| Id | Form | Meaning |
|---|---|---|
| room id | `r_` + 128-bit random hex | stable, opaque, never derived from the name |
| room name | 1-64 printable chars, no markup | display only, **not globally unique**, never a lookup key |
| site id | fingerprint of the site gateway's ed25519 key | one remote LAN |
| device id | fingerprint of a per-device ed25519 key | one enrolled guest or site, individually revocable |
| host key | SHA-256 of the pnode's SSH host key, base64url | pinned in the invite; a changed key is a hard refusal |

## 3. Roles and capabilities (default deny)

`owner` actions never cross the WAN. A WAN peer is `site_gateway` or `guest`:

| Capability | site_gateway | guest |
|---|---|---|
| `room.sync` (queue/ownership replication) | yes | no |
| `queue.read`, `queue.propose`, `cast.request`, `media.range`, `presence` | yes | yes |

Never granted to any role, invite or PIN: shell, PTY, exec, port forwarding, agent forwarding, SFTP, subnet
bridging, private-address proxying, admin, settings writes, updates, library browsing, filesystem reads, raw device
control. Local libraries are shared only per room and only as scoped range requests. Moderation stays host-only.

## 4. Transport

- **Native peers** use SSH on TCP 6666 through a maintained library (no system `sshd`, no custom crypto), with the
  host key pinned from the invite. The server offers one application subsystem, `smoothcast-federation-v1`. There is no shell,
  PTY, exec, `direct-tcpip`, `tcpip-forward`, agent or SFTP channel is ever accepted.
- **Browsers cannot speak SSH.** Decision: a browser join is advertised only when an owner-enabled HTTPS/WSS ingress
  exists, demultiplexed on the same TCP 6666 by the first bytes (`SSH-` versus a TLS ClientHello), so no second public
  port appears silently. The certificate must be trusted by browsers (owner-supplied domain with ACME DNS-01);
  without it the UI offers native handoff only and says so. No plaintext credential ever travels over the WAN.
- Rendezvous or relay servers are a separate opt-in design; none is assumed, and none is used by default.

## 5. Invite and enrolment

Link: `smoothcast-federation://HOST:6666/v1?room=NAME&fp=HOSTKEY_SHA256`. It carries the **direct authenticated
endpoint**, the room name and the pinned key. The PIN is entered separately. A room name alone never resolves
anywhere. An optional full invite may carry `#pin=NNNNNNNN` in the fragment only, behind a clear secret warning;
the fragment never reaches a server or referrer and is stripped on use. Hosts must be public addresses or names, so
an invite cannot point the client at a private address (SSRF).

1. Client connects, verifies the pinned host key, then sends room name and PIN over the encrypted channel.
2. The 8-digit PIN is eight decimal digits from a CSPRNG, zero padded (about 26.6 bits). It is an **enrolment token, not a
   standing credential**: single use, expires after 15 minutes, rotates on regenerate, and closes on use.
3. Throttling: 5 failures per source and 20 per room in 10 minutes. A throttled source never learns whether its guess
   was right. Reaching the room limit burns the PIN, so the owner must regenerate it.
4. A successful PIN registers the device's public key; every later connection authenticates by that key. Each device
   is individually revocable, and revoking closes its live sessions.
5. Resource budgets: at most 8 sites, 64 guest devices and 128 live sessions, plus per-source and per-room rates.

## 6. Threat model

| Threat | Control |
|---|---|
| Hostile WAN peer, scanner | gateway off by default; only the subsystem; pre-auth budget; no banner detail |
| PIN guessing | CSPRNG, 15-minute single use, per-source and per-room throttle, PIN burns on room-wide guessing |
| Stolen invite | needs the PIN too; PIN single use and short-lived; per-device revocation; fragment PIN stripped |
| Rogue site | `site_gateway` has no admin or file capability; revocable; scoped media ranges only |
| Replay | per-operation ids, monotonic cast ownership, session-bound nonces (#8447) |
| DNS rebinding, SSRF | invite hosts must be public; gateway never proxies to private addresses; Host/Origin checks stay |
| Resource exhaustion | hard caps above, bounded queues, bounded reconnect backoff |
| Secret leakage | `redact()`; no PIN in logs, URLs, referrers or telemetry |
| Router or firewall abuse | exact TCP 6666 only; owned mappings only; no router password, no firewall disable (#8445) |
| MITM at first contact | host key pinned in the invite; an unpinned first contact is refused |

Privacy invariants: local discovery and casting stay local; no library is shared without an explicit per-room grant;
no site learns another site's private addresses; closing federation removes only the mappings and rules SmoothCast
created, stops WAN sessions and the listener, and leaves LAN service and playback untouched.

## 7. Opt-in and disable

`FederationConfig.enabled` is false by default and `listener_allowed` needs an enabled flag and a valid room name.
No public mapping exists until the authenticated listener is ready and the owner has consented. Reachability is
reported truthfully (direct, blocked, unverified); a router mapping alone is never success.

## 8. Downstream tickets

- #8444 gateway and enrolment, implements section 4 and 5 behind `FederationConfig`.
- #8445 NAT and firewall lease, verified off-LAN reachability, consent for any elevation.
- #8446 Settings UX: Global access, PIN reveal and regenerate, QR, copy link, device list, revoke, close.
- #8447 multi-LAN routing: reuse mesh queue, idempotent operations, partition reconciliation.
- #8448 enablement gate: security review, lifecycle and exact-SHA qualification before any shipment turns it on.

Security review is mandatory before any enablement. Tests never mutate a real router or firewall.
