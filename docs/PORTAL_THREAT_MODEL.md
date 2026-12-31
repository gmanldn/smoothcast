# Portal trust model and authorization boundary

Scope: the LAN room portal in `src/portal.py`, `src/portal_screens_http.py`,
`src/portal_mesh_http.py`, `src/api_spec.py`, `src/portal_uploads.py`. Trust
model: the **trusted home LAN** (docs/VISION.md#trust-model-the-trusted-home-lan).
Anyone who can reach the selected private LAN interface can see the login page;
with joining open by default, anyone on that LAN can control playback unless the
House PIN is enabled.

## Attackers considered

| Attacker | Example |
| --- | --- |
| Buggy or hostile device on the LAN | sends garbage HTTP, floods requests, replays old cookies, spins up many browser guests |
| Misconfigured clone | copied room config gives two hosts one stable entry name or one PIN |
| Hostile web page in a guest's browser | CSRF, DNS rebinding, cross-origin requests; cannot forge the session cookie or the per-session CSRF token |
| Out of scope | a hostile resident, a shared office/dorm network, the internet |

## What a session guarantees

- Joining (`POST /api/login`) returns an HTTP-only, same-site session cookie
  and a per-session CSRF token.
- State-changing requests require the session cookie **and** the CSRF token and
  a matching Host/Origin header (docs/LAN_PORTAL.md#security-and-limits).
- Routes are additionally gated by the declared capability in
  `src/api_spec.py` (`ROUTE_CAPABILITIES`): `room:read`, `room:write`,
  `media:read`, `mesh:read`, `uploads:create`, `uploads:manage`,
  `link:acquire`, `link:search`, or `None` for public read-only routes.
- Media is addressed only by opaque queue IDs; host paths never reach a browser.
- Revoking a guest drops their screens and media reads immediately.

## Defences

- **Authentication boundary.** Public routes (`/`, `/api/config`, `/api/login`,
  `/api/openapi.json`, `/silence.wav`, `/screen`, `/nodes`, mesh library reads)
  need no cookie. Everything else requires a valid session.
- **CSRF + Host/Origin.** Every state-changing request checks the CSRF token
  and the allowed Host/Origin.
- **Optional HTTPS (#340).** One more listener on the same private address, off by default, TLS 1.2 or
  newer, with the owner's certificate. It accepts only the certificate's names as Host and only its own
  `https` Origin. Its cookie is separate (`__Host-`, Secure), so a session never crosses between the two.
  No redirect and no HSTS: either would shut guests out of the plain room.
- **Per-participant rate limits.** Token buckets per authenticated participant
  (room reads, mutations, upload control/chunks); exceeding a budget returns
  HTTP 429 with `Retry-After`.
- **Bounded concurrent commands.** At most two outstanding commands per
  participant; one guest cannot monopolise the shared queue.
- **Media serving limits.** At most 8 concurrent streams and 2 conversions per
  room; symlinks, directories and vanished files are refused at open time.
- **Upload containment.** Mode-0700 cache directory, mode-0600 partial files,
  at most 3 active transfers, 512 MiB free-space reserve, fsync per chunk,
  content-range validation, no whole-file in memory.
- **Off-thread status.** `GET /api/status` reads a GTK-published snapshot, so a
  busy UI never makes phone polling block.

## Local network survey (#710)

The Room survey (`/api/survey`, `src/room_survey.py`, `src/lan_sweep.py`) is an owner-approved
light active look at this computer's own subnet. Bounds: RFC1918 IPv4 only, own subnet capped
to a /24; ICMP echo via a fixed-argv `ping`, at most 3 per second with jitter, shuffled, one
sweep per 5-10 minutes plus passive neighbour-table reads; hard 7-minute sweep deadline;
cancellable daemon on the task runtime; skipped while the host is busy, doubled back-off
under load; entries cached 10 minutes and capped at 96 (256 raw rows). No TCP/UDP port
probe, banner, external lookup or traffic content. The neighbour table's MAC is mapped to a
device type in one expression and discarded; it is never returned, stored, logged or sent.
Visibility: IPs, models and non-SmoothCast devices are host-only, enforced by an allow-list
in `room_survey.redact`; guests get SmoothCast names and receiver names/types, with salted
entry ids that cannot be reversed to an address. The host toggle (`POST /api/survey`,
`room:host`, CSRF) defaults on and forgets results when turned off. The scanner never starts
under `SMOOTHCAST_TEST_CONTEXT=1`.

## Residual risks (accepted)

- The room is plain HTTP on a trusted LAN. Anyone on that LAN segment can see
  media sent to a screen in the same way as the dashboard.
- On an open room, being on the Wi-Fi is the invitation; the House PIN becomes
  the room authority when enabled. Keep the desktop screen and any House PIN
  private; closing SmoothCast stops the listener.
- Capability declarations in `src/api_spec.py` are checked at request
  dispatch. The route contract test keeps declarations in step with the
  handlers, and requests missing a required participant capability are denied
  with HTTP 403.
