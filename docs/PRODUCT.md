# What makes SmoothCast different

**Media, Automatically** — the canonical SmoothCast product tagline.

Use this exact spelling, capitalisation and punctuation across the splash screen, WebGUI, manual and product documentation.

SmoothCast aims to be the tool you reach for to **play media on every screen in
the house and let everyone in the room take part**. This page states the
promise, the guarantees behind it and the honest limits today.

## The promise

1. **Everyone participates, nobody installs.** A guest scans a QR code, gives a
   name (and the house PIN only if one is set) and can add music or films from their own phone, vote, reorder the queue
   and control playback.
2. **Every device is a target.** Chromecast, DLNA TVs and any browser (as a
   *screen* or *speaker*) appear in the same flow. Pick media, pick a target,
   play.
3. **Host or client.** One computer holds the media and runs the app (the
   **host**); every other device only needs a browser. More than one host can
   share a network.
4. **It does not break.** Playback is owned by one party at a time, commands are
   sequenced and idempotent, and a misbehaving phone, screen or receiver cannot
   interrupt what is playing.
5. **It stays yours.** No account, no cloud, no tracking, never reachable from
   outside your home. Being on the home Wi-Fi is the invitation: SmoothCast
   trusts the people on your LAN (see the [trust model](VISION.md#trust-model-the-trusted-home-lan)).
   The House PIN is optional; trusted-LAN rooms can be PIN-free.

The long-term direction — one mesh of nodes, web clients and targets controlled
as one, with a shared queue — is set out in [VISION.md](VISION.md).

## Roles

| Role | Needs | Can do |
| --- | --- | --- |
| **Host** (headless daemon) | Media, Python runtime, FFmpeg | Owns the queue and receivers; casts to Chromecast/DLNA; serves media to screens; hosts the room |
| **Controller** (guest browser) | A browser (and the house PIN, if set) | Add/upload media, vote, reorder, play, pause, seek, volume |
| **Screen / speaker** (any browser) | A browser, the house PIN if set, one tap | Plays the shared queue on itself, direct or host-converted |
| **Cast / DLNA target** | A compatible TV or speaker | Plays what the host sends |

A device can be several of these at once: a phone is a controller and, if its
owner wants to listen privately, also a speaker.

## Guarantees (and where they are tested)

- **Fenced control.** Mutations carry revision and command IDs; stale or
  replayed requests are rejected (`tests/test_portal_commands.py`).
- **Isolation.** A screen is an independent target; commanding it never touches
  the host's Cast/DLNA session (`tests/test_portal_screens_http.py`).
- **Bounded everything.** Screens, streams, conversions, uploads, sessions and
  queues have hard caps and expiry (`tests/test_portal_screens.py`).
- **Clean teardown.** Conversion processes die with their connection; revoked
  guests lose their screens and media access at once.
- **Honest errors.** When something cannot work (unsupported format, no FFmpeg,
  receiver busy, screens disabled) the user sees why.

## Current implementation and limits

- The room is plain HTTP on the trusted home LAN by design. [HTTPS](LAN_PORTAL.md#https-as-well-optional)
  (#340) can be switched on beside it, for what browsers only allow there, such as a phone's microphone. The House PIN is optional; screen and controller access remain separately permission-checked.
- Screens are driven from the room; the host's output dropdown does not yet list
  screens as a Cast-style receiver (#356) and screens do not synchronise with
  each other (multi-room sync is future work).
- Real-device and browser qualification is tracked in #208. Automated checks
  use loopback listeners, synthetic media and fake receivers.
- A browser can only play what it can decode; conversion needs FFmpeg on the
  host and is software-only, so very high bitrates can stress a small host.

## Roadmap pointers

The compact Queue add toolbar (#4347), more resilient upload lifecycle (#1244), international metadata/artwork enrichment (#4173, #4918) and Media **Smart Upload** (#4930) are owner-directed requirements, not completed features. Follow the issue tracker and normal prioritization; the owner has lifted the #4787 release freeze.

Automatic node membership (#418, replacing manual pairing #358), shared host
libraries (#349), node-to-node transfers (#357), the now-default headless host (#2007) and event-push room channel (#316). The order of work, and what
is deferred, is in [#511](https://github.com/gmanldn/smoothcast/issues/511).
