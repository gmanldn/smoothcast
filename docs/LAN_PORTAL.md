# SmoothCast shared room

The windowless SmoothCast daemon serves a web room on the selected private LAN interface. Start or attach using `sc.py`; the terminal prints the room URL and the browser opens the web UI. On the same local network, enter your name and join the shared queue. Joining is open by default on the trusted home LAN; an optional House PIN can be enabled in Settings. The daemon owns room and receiver authority; commands are routed through its owner scheduler, not a GTK thread. See [headless lifecycle](MESH2_LIFECYCLE.md).

Each person can add audio or videos from their device, add uploads to the queue
instead of playing them immediately, vote on titles, reorder or remove entries,
clear Up Next, start a title, skip forward/back, and use play/pause, stop, seek
and volume. Clearing Up Next never stops or replaces the active cast.
Queue moves, removals and clears carry the latest queue revision; if another
client or the desktop changes the order first, the stale edit is rejected and
the dashboard refreshes before the user retries. Edits also use per-participant
command IDs: an identical retry returns its original receipt, while reusing an
ID for a different edit is rejected. Recent receipts are held in a bounded
two-minute cache.
Authenticated remote traffic is bounded independently for each room participant, not by
IP address or a browser-supplied client ID. Defaults are token buckets for
read requests (16-request burst, replenishing 4/second), transport/queue
mutations (12-request burst, 6/second), and upload control/chunks (40-request
burst, 20/second). Exceeding a budget returns HTTP 429 with a `Retry-After`
header; the browser delays polling and retries upload chunks, while
transport actions display a visible refusal rather than continuing to flood.
The control dispatcher also permits at most two concurrent outstanding
commands per participant, so one guest cannot monopolise the shared queue.
Limits do not apply to the host's local desktop controls. The limiter stores
at most 512 recent participant/route buckets and contains no media-path data.

For dependable touch control, the room holds a pressed queue button through
the click event even if a live update reorders Up Next. Rows and action IDs
remain stable across refreshes; outstanding taps show a waiting message and
the latest unsent seek/volume intent supersedes older unsent values. Dragging
the volume slider coalesces changes into at most one request per 150 ms and
commits the final value when released; while a slider is being edited, live
receiver updates do not move its thumb.

The slider and mute act on the TV's or speaker's own volume, for host and
guests, and the slider shows the level the TV reports, including changes made
with its remote. Nothing sets a volume on cast start, page load or reconnect,
and an unreported level reads as unavailable. Guests have the full range, with
no guest ceiling. Any attenuation left on the cast stream is returned to full
when the volume or mute is changed.

The room also shows live presence and a bounded activity feed. The feed says who
changed the sound, for example "Sam set Bass to +2 dB"; repeated changes to one
control within ten seconds are one entry with the final value. An open room
refreshes about every two seconds while visible, backs off if the host stops
responding, and refreshes again when you return to the tab. Votes are a
visible signal and are preserved across refreshes; queue order remains under
the room's control so nobody's film can be silently displaced.

Status responses read a versioned snapshot published by the desktop's GTK
thread, so a busy UI does not make phone polling wait for a UI callback. The
response includes `snapshot_age_ms`; playback and control mutations publish a
fresh snapshot, and progress is refreshed by the normal UI tick.

The **On your network** card in the desktop app and dashboard lists currently
playing, buffering or paused media reported by reachable Cast and DLNA
receivers discovered on the LAN. It refreshes every 15 seconds, shows the
receiver, media title and available progress, and never sends commands to those
other receivers. Unreachable devices are omitted; titles in the dashboard are
visible only after joining the room.

The **Nearby SmoothCast hosts** list uses a separate, versioned DNS-SD record
to show other SmoothCast instances on the LAN. It contains only a random
instance identifier, friendly host name, protocol version and capability names;
it does not contain a PIN, session, user nickname or media path. Opening another
host takes the browser to that host's own join prompt. Discovery alone cannot
transfer a file or issue Cast commands. If multicast discovery is unavailable,
the UI reports that state rather than implying that no peers exist.

The Room pane's **Around this room** survey merges those two sources with the Cast
and DLNA receivers SmoothCast already discovers and the targets other mesh nodes
report. For the host it also lists other devices on the local subnet with their IP,
hostname and an inferred device type, marked **On the mesh** or **Seen on LAN**.
Guests see only SmoothCast computer names and receiver names and types: never an IP
address, model or other device (`GET /api/survey` redacts by role on the server).
The host can turn the light scan off in that pane (`POST /api/survey`, default on); the
pane says plainly that it scans the local network lightly. The scan is a few ICMP
pings per second at most over this computer's own private subnet (never wider than a
/24), one sweep every 5-10 minutes plus passive neighbour-table reads, skipped while a
cast is starting or the machine is loaded. It opens no TCP or UDP port, never shows or
keeps a MAC address, and results expire after ten minutes. If a source is unavailable
the pane says so instead of showing an empty list.

The address is a friendly mDNS name such as
`http://smoothcast-lounge.local:PORT/`. SmoothCast derives the name from the
machine hostname, prefixes it with `smoothcast`, and advertises it with
mDNS/Bonjour when the `zeroconf` dependency is available. The card also shows
the numeric IP address as a fallback for networks that block multicast DNS.

Scan the room QR with your phone camera to open the room link — the stable
`http://smoothcast.local:PORT/` entry name while it is claimed, or the numeric
`IP:PORT` when multicast DNS is unavailable. The QR is generated locally and
contains only the address, never a PIN. You can also use **Copy link**. Because
the QR prefers the stable entry name, a code printed for the wall keeps working
after the machine's address changes.

`http://smoothcast.local/` works when the primary room has a listener on
TCP port 80 and the client resolves the name to that room. The listener
redirects the browser to the room's actual port when necessary. The
installation readiness check must use the native resolver and verify the
portless URL, the room page and its build identity. A check from the installer
host confirms its view of the LAN. Native qualification also opens the URL
from a second device on the same network.

A primary with failed mDNS initialisation or registration retries after two seconds, backing off to at most 30
seconds while it retains the primary role, including when port 80 is the room
port. Demotion and shutdown cancel pending retries. Diagnostics distinguish
`entry.mdns.unavailable`, `entry.mdns.init_failed` and
`entry.mdns.registration_failed`; repeated identical failures in a primary
session are logged once. Numeric node access remains available during recovery.

### SuperQuiz at `superquiz.local`

The computer that holds `smoothcast.local` also publishes `superquiz.local`
with the same address, a few seconds after start. `http://superquiz.local/`
redirects to `http://superquiz.local:666/`, then to `/superquiz/`, with no PIN.
It uses the same port-80 and port-666 listeners, so Linux needs only the helper
below, once: `python3 ~/.local/opt/smoothcast/setup/lan80_install.py`. Nothing
else is installed; quitting withdraws the name.

Under this name only `/superquiz` answers; portal pages and APIs return 404.
That is scoping by `Host`, not a second security boundary: the numeric address
and `smoothcast.local` on the same port remain the portal with its usual rules.

If another device already answers for the name it is left alone, logged as
`entry.superquiz_conflict`, and retried every 30 seconds; there is no
numbered fallback. If port 666 is unavailable the redirect uses the port the
room bound (`entry.superquiz_port`). If port 80 is unavailable, open
`http://superquiz.local:666/`. Publishing does not need Avahi. Opening the name
does need mDNS on the client: Apple devices have it, Linux needs
`libnss-mdns`, and Windows and Android vary by version and browser.

### Receiver catalogue and real-LAN homepage acceptance

The headless room scans Cast and DLNA independently of the open browser or
selected receiver. The automatic scan refreshes when its last attempt is
30 seconds old, with at most one in flight and one explicitly requested
follow-up. A failed protocol retains its last known rows; a wholly empty
successful scan has a 90-second grace window after the last observation.
The mesh consumes this same catalogue rather than an empty stand-in.

From the actual installation host and a second device on the same LAN,
run `wget --no-proxy --timeout=5 --tries=1 --max-redirect=1 -qO- http://smoothcast.local/`
or `python3 scripts/check_lan_homepage.py`. The check must return the
SmoothCast homepage from the portless URL, following at most one redirect.
This is explicit native acceptance; the fake Chromecast test uses real
loopback HTTP with virtualised DNS and port 80, not the physical LAN.

### HTTPS as well (optional)

Browsers give a page the microphone, and a few other things, only over HTTPS or on the computer's own
`localhost`. So a phone can sing into karaoke only if the room is also served over HTTPS (#340). It is
off by default and plain HTTP keeps working beside it.

1. Get a certificate your phones already trust, for a name whose address is the SmoothCast computer's
   home address, such as `tv.example.com` → `192.168.1.20`. With a domain of your own, Let's Encrypt
   gives one through its DNS challenge; nothing has to be reachable from the internet. Some routers
   refuse names that lead to home addresses ("DNS rebind protection"); allow this one name there.
2. Put it in the folder `https` beside SmoothCast's settings file as `cert.pem` (the full chain) and
   `key.pem` (no password, readable by your account only: `chmod 600`). Links to those files work.
3. Switch on **Also serve the room over HTTPS** in Settings and restart the room. Settings then shows
   the address, for example `https://tv.example.com:8443/`, or what is wrong.

- A certificate you sign yourself works only on devices where you installed its authority. SmoothCast
  never makes or installs a certificate, and never asks you to click past a browser's warning.
- A missing, expired, mismatched or unreadable certificate keeps HTTPS shut and leaves the room alone.
  A renewed one is picked up within about a minute, without a restart.
- Only the windowless room serves HTTPS; the room of the desktop window does not.
- Whether the name leads to this computer is checked once, when the room starts.
- Each address has its own sign-in. A page opened over HTTPS shows an HTTPS invitation and QR.
- `SMOOTHCAST_HTTPS` (`0` or `1`) overrides the setting. `SMOOTHCAST_HTTPS_PORT` changes the port from
  `8443`. `SMOOTHCAST_HTTPS_NAME` picks the name, which a wildcard certificate needs.

### Port 80 on Linux

A stock Linux user may not bind ports below 1024 (`net.ipv4.ip_unprivileged_port_start`
is 1024), so without setup the bare URL is refused while
`http://smoothcast.local:PORT/` works. SmoothCast never elevates itself. It tries
an ordinary bind, then the narrow root-owned `lan80-bind` helper, and otherwise
keeps the numeric URL. The reason is recorded in the error log (once per
address and reason) as `entry.port80.needs_setup` (no permission and no helper
installed), `entry.port80.helper_failed`, `entry.port80.in_use` (another program
holds port 80; it is never replaced) or `entry.port80.bind_failed`.

Automatic node ports start at TCP 666 on the selected private LAN interface,
then try 667–675 on collision. Explicit high-port choices are preserved. On
Linux, the versioned root-owned lan-bind-v2 helper accepts only TCP 80 and
666–675; the old port-80 ABI remains a compatibility fallback. The new helper
requires explicit administrator consent, never automatic privilege escalation.
If privileged ports cannot be acquired or the range is exhausted, the room
tries 8080–8089, then an OS-assigned port, and reports its actual URL. Separate
hosts can use the same numeric port because their IPs differ. The existing
primary-election lease owns the portless alias; don't bounce a healthy listener.
Unprivileged listener logic follows the official develop application update;
new privileged helper ABI revisions require explicit provisioning. Native
macOS/Windows privileged-port provisioning is not yet qualified. It does not check a port and bind later. It uses Python's
standard-library `http.server` module; no web framework, portal package or
additional runtime dependency is installed. The page, styles and scripts are
served locally with no external assets.

## LAN swarm roadmap

The following roadmap is historical where it conflicts with the implemented Mesh2 services. Use [Mesh2 lifecycle](MESH2_LIFECYCLE.md) for the current topology. Owner-directed Queue compaction, upload resilience and Smart Upload remain tracked in #4347, #1244 and #4930; they are not claimed complete.

SmoothCast is moving toward a live LAN swarm of full instances, paired browser
guests and media targets. Each full instance can host a room and discover nearby
instances, Chromecasts and DLNA renderers. A room has one authoritative shared
queue for music, films and other media. Trusted participants collaborate on that
queue, and a full instance can host its own room while serving as a source or
receiver for another. Browser guests get the same everyday queue and playback
controls where the chosen route supports them.

The source and target pickers should update as devices join, leave or change
capabilities. SmoothCast should choose a reachable, compatible and authorised
route for each play request without disrupting existing playback.

File transfers work in either direction in the planned swarm. A node can offer
to send a copy or ask another node for file access. If the other node approves
the request, the requester can browse the approved media, select files and
transfer copies into its own instance. Transfers should use bounded storage,
show progress, support cancellation and resume after an interruption. Completed
copies should be verified before they become available to the receiving room.

Today the nearby host list opens other rooms and the portal accepts uploads
from the guest's own device. Follow [the swarm roadmap][swarm],
[peer pairing][pairing], and [node-to-node file transfers][transfers] for the
remaining work.

[swarm]: https://github.com/gmanldn/smoothcast/issues/352
[pairing]: https://github.com/gmanldn/smoothcast/issues/358
[transfers]: https://github.com/gmanldn/smoothcast/issues/357

## Screens: browsers as playback targets

Any phone, tablet, laptop or smart-TV browser on the LAN can become a **screen**
(video) or **speaker** (audio) for the room, with nothing to install. Open
`/screen` on the host's address (for example `http://smoothcast-lounge.local:PORT/screen`),
name the device, enter your name (and the House PIN if enabled), and press
**Start screen** once so the browser allows sound. The device then waits for the
room to send it something and keeps itself awake where the browser supports a
screen wake lock.

`GET /join-slate.png` is a public 1920×1080 PNG (room name, join QR and the
numeric `IP:PORT` address, never a PIN) suited to an idle-TV slate; it keeps the
numeric endpoint so a phone on a network that blocks mDNS can still join. It
returns 503 when the QR/imaging libraries or a numeric address are unavailable.

On a smart-TV browser that offers only a remote, the screen page has a **lean-back**
mode: arrow keys move focus between the visible controls, **Enter** activates the
focused button, **Escape** leaves full screen or clears focus, and **F** toggles full
screen. Focus is always drawn, hidden views are skipped so no control is unreachable,
and on wide screens the controls and their targets grow for viewing from a sofa.

From the **Screens** card on any paired guest's dashboard, pick an item from the
shared queue and press **Play**. Screens are independent targets: controlling
one never stops, replaces or takes over the host's own Cast or DLNA playback.
Play, pause, resume, seek, stop and volume are sequenced per screen; an
identical retried command returns its original receipt, and a late report about
an earlier item cannot overwrite a newer one. Starting an item from the card
also makes the screen *follow the queue*: when an item finishes, the next
playable one starts. Unplayable entries are skipped rather than stalling.

**Delivery.** The browser tells the host which container types it can decode.
If it can decode the file's container, SmoothCast serves the original file with
byte-range support (**direct**). If a direct stream fails because of an
unsupported codec, the screen asks for the converted stream automatically.
For other formats (for example AVI or AIFF) the host runs FFmpeg to produce a
progressive fragmented MP4 (**converted by host**): at most two conversions run
at once, they run at below-normal priority, they are killed the moment the
screen disconnects, and a converted stream that drops while paused resumes at
the same position. Seeking a converted stream restarts it at the new position.

**Security and limits.**

- Screens, polling, commands and media require a paired session cookie. Every
  state-changing request also needs the CSRF token and a matching Host/Origin.
  Only the session that registered a screen may poll or report for it; any paired
  participant may send commands, like the shared queue.
- Media is addressed only by the room's opaque queue IDs and only items
  currently in the shared queue can be streamed. Host paths never reach a
  browser; symlinks, directories and files that vanished are refused at open time.
- Removing a guest or signing everyone out removes their screens immediately and
  blocks further media reads. A screen that stops contacting the host is shown as
  not responding after 12 seconds and removed after 30.
- At most 8 screens, 8 concurrent media streams and 2 conversions per room.
- The host can turn guest screens off in **Preferences > Playback > Shared room**;
  media requests are then refused with a clear message.
- The room still uses plain HTTP on a trusted LAN (see below). Media sent to a
  screen is visible to that LAN segment in the same way as the dashboard.

## YouTube and BitTorrent link acquisition (#587)

### Search YouTube from Find (#593)

Enter a song, artist or video title in **Find & Play** and select
**Search YouTube**. House results remain separate; typing alone does not send
a query to YouTube. Up to ten single-video results show the title, channel and
duration when known. Confirm that you are authorised to acquire the media and
select **Add to Up Next**. The existing acquisition activity reports actual
progress and verified queue acceptance; search itself never downloads media.
A guest never needs to install anything. The host must enable the isolated
YouTube worker described below; otherwise the search control is unavailable.

The authenticated CSRF-protected `POST /api/search/youtube` accepts
`{"q":"search text"}` (1–200 characters), returns a bounded `results` array
of `id`, `title`, `channel` and nullable `duration` in seconds, and does not
change the queue. Results are projected from metadata-only yt-dlp output through
the same owner-configured sandbox, with one concurrent search process per host,
a 20-second deadline and 512 KiB output budget. No third-party thumbnails,
arbitrary result URLs or raw tool output are forwarded. Selection submits the
canonical video link to the existing `POST /api/link-jobs` endpoint. Live
search/provider qualification on native installations remains #588.


In **Up Next → Add a link to Up Next**, a paired guest can submit one YouTube
video or BitTorrent v1 magnet, confirm their authority to acquire the media,
and watch the acquisition in the same room feed as other guests. The network
view shows the room host's active jobs as well. Pending acquisition is not
playback: the ordinary queue changes only after the host validates the complete
file and accepts the queue operation. A newly verified link is inserted immediately
after the current queued item (or first when the current item is not queued),
using the live owner revision. The current receiver is never taken over.
Pending and failed YouTube acquisitions are displayed below committed Up Next
items. If acquisition fails, an authenticated participant can explicitly choose
**Open in YouTube** to navigate to the official watch page on their device,
including any adverts. This is not room playback or automatic queue advance.
The status feed still contains no source identity or URL; the explicit
handoff resolves an opaque failed-job receipt and returns a no-store redirect.
When a compatible Cast receiver is selected and the owner permits YouTube,
the web Find and pasted-link controls instead submit a canonical video identity
directly to Up Next (no extractor or download required). A failed YouTube
acquisition can also be converted to a native queue item via **Queue for TV**.
The queue persists these typed identities alongside local files. When reached,
SmoothCast asks the selected TV's installed YouTube app to play that video,
using the existing PyChromecast MDX integration; adverts are handled by YouTube.
Only a fresh, exact video and receiver/media session acknowledgement counts as
playback. Automatic advance requires a matching explicit FINISHED event.
Some receivers or YouTube videos may not expose that evidence or allow playback;
in that case the room does not claim success or skip automatically. The queued
row offers an explicit **Open in YouTube** device/browser handoff instead.
The legacy isolated acquisition API and other media sources remain available.

The initial executor is the **room host**, not a randomly chosen mesh node.
One active worker and at most four outstanding jobs per room; the same
canonical source is coalesced, and a retried browser request has a receipt.
The list shows pending/resolving/downloading/verifying/queueing/ready or a
failure/cancellation. Bytes and rates come from worker reports; unknown totals
remain indeterminate. No source URL, tracker, infohash, host path or peer IP
is published in the acquisition feed. The submitting guest can cancel before
the file enters Up Next and can retry a failed or cancelled download
(`POST /api/link-jobs/retry`); verified previously acquired media is reused
instead of downloading again.

Link downloads default to **on**, and run only through a qualified isolated
worker. The owner can turn off `portal_link_youtube` or `portal_link_magnet` in
Settings → Shared room; restart the room for a change to take effect. On Linux
the app sets up and tests its own launcher when the room starts
([LINK_SANDBOX](LINK_SANDBOX.md)). The `.deb` packages carry `yt-dlp`; a source
install uses the one in its own environment. `aria2c` and FFprobe come from the
system. An owner's own launcher can replace it: an absolute executable path in
the host environment variable `SMOOTHCAST_LINK_SANDBOX`. That launcher must enforce the local owner's egress and filesystem policy:
deny internal/private/link-local destinations (including DNS rebinding),
expose only the job staging directory and required read-only runtime,
enforce a hard disk quota, and kill the entire descendant process tree.
It receives the executable and individual arguments, never a shell command.
**Do not use a pass-through launcher**. SmoothCast cannot attest an arbitrary
launcher's OS-level restrictions. Install optional engines with the platform setup's `--link-tools` flag.
Use `smoothcast --link-check` for bounded local diagnostics. Preferences
shows missing prerequisites without starting a worker.
macOS and Windows source installs have no launcher of their own yet, and qualification with real
providers is outstanding; unavailable workers are shown as
unavailable instead of silently attempting unrestricted downloads.

When the host allows a link kind but its worker is not qualified, a submitted
link is kept as a **waiting** row in the acquisition journal and runs nothing.
It starts by itself, once, when the worker qualifies and the submitter's session
is still active. A waiting row survives a restart, but sessions do not: any
paired guest who may add links can then press **Retry** to start it, or remove
it. "Cast now" is not remembered for a waiting row. A link kind the host has
switched off is still refused.

The first slice accepts HTTPS single-video YouTube links (not playlists or
active live streams) and v1 public magnet infohashes. Guest tracker/webseed
parameters are discarded. BitTorrent metadata is acquired first via DHT,
matched to the requested infohash, checked for unsafe paths and aggregate
size, and the largest supported audio/video file is selected. Private,
v2-only, unsafe or oversized torrents are rejected. No post-download seeding
is requested. Free disk space is the only size limit: a download starts when the
file fits with 3 GiB to spare, and stops if free space falls below 1.5 GiB.
The time budget is 30 minutes for files up to 2 GiB and grows with the size,
to 12 hours at most. Only completed readable audio/video is offered to Up
Next; acquisition does not bypass DRM or access controls. Acquire only media
you are entitled to download.

A `.torrent` file (up to 2 MiB) chosen or dropped in the existing file picker,
or a magnet dropped onto the page, is added to Up Next in one step. So is a
YouTube or magnet link pasted anywhere on the page, including the Live, Queue and
Find boxes, with the same checks as the add-link box. Other text fields keep what
is pasted into them, and the clipboard is never read except on a paste. If the
link cannot be added it stays in the box with the reason. The paste box is always
open at the top of Queue and of Live's controls. Pasting away from those boxes
leaves you on the same screen with a short message and an **Open Queue** link; a
refused link is kept in Queue's box. The file is reduced to its
bare v1 infohash, so its trackers and webseeds are never used and metadata is
fetched again exactly as for a pasted magnet.

Find's **Add to queue** also works without a ready worker, as a waiting row, where
the host allows magnets; **Cast now** does not.

Available workers advertise `acquire-youtube-local` and/or
`acquire-magnet-local` in existing mesh node capabilities. These mean the
node can run the indicated local provider, not that it accepts remote jobs.

Other compatible hosts also report their active acquisition jobs in Live Mesh.
Peer observations use the separate negotiated read-only telemetry protocol
([Mesh protocol](MESH_PROTOCOL.md#acquisition-observations-meshacquisitiontelemetryv1));
unknown or stale progress is explicitly labelled. This is observation of
jobs initiated in each room, not remote assignment.

Acquisition receipts are checkpointed in the private link-acquisitions
cache before a worker starts and again before queue submission. No session
keys, request identifiers, filenames or raw submitted URLs are persisted.
A single-writer OS lock prevents an overlapping room restart from opening
the same cache while the old worker is still delivering. After a restart,
unfinished jobs require a new authorised submission; ambiguous queue
delivery is preserved and never automatically replayed. Previously accepted
jobs are historical receipts, not proof that the recovered queue still
contains the media. Damaged or busy recovery storage disables acquisition
without disabling playback. Retained downloads are bounded by free
disk space and by a count of 128 jobs. Files that might still be queued or
playing are never automatically evicted; owner review is required at 128.

**Remaining work:** authenticated remote assignment and verified node-to-node
delivery, engine-verified resume and safe cache reuse/eviction, secure worker provisioning. Follow
[#587](https://github.com/gmanldn/smoothcast/issues/587),
[#588](https://github.com/gmanldn/smoothcast/issues/588),
[#589](https://github.com/gmanldn/smoothcast/issues/589) and
[#590](https://github.com/gmanldn/smoothcast/issues/590).

**Headless acceptance evidence (#593).** No live search, download, receiver or
GUI is involved:

```sh
python3 -m pytest -q tests/test_link_acquisition.py tests/test_link_acquisition_hostile.py
python3 -m pytest -q tests/test_portal.py tests/test_openapi_contract.py
```

These cover result projection and bounds, malformed rows and queries, the
isolated metadata-only command, the one-search-at-a-time capacity limit,
authenticated CSRF-protected access (403 without a session or token), a disabled
or revoked worker/session, selection with a stable retry request ID and
search-to-verified-queue delivery. Real-device and sandbox-qualification
results are tracked separately (#588, #208) and do not gate this feature.

## Recovering a room queue

While a room is running, SmoothCast checkpoints the ordered queue into a
private file on the host. The file contains local media references and a format
version. On the next start it restores available items automatically, in order,
and reports missing files or unfinished uploads; no recovery prompt is shown. A
damaged checkpoint is kept for inspection rather than deleted.

Recovery does not start playback or restore guest sessions. Guests rejoin the
current room using its current access settings.

## Access and privacy

- A new unpredictable PIN is generated each time the portal starts or changes
  interfaces, but it is only required when **Require a house PIN to join** is
  enabled. The PIN uses six digits so it is easy to read aloud. With the switch
  off (the default), the login page shows only a name field and joins
  immediately; a name already remembered by the browser joins on load.
- After joining, the browser receives a temporary, HTTP-only, same-site session
  cookie tied to one named participant. Sessions expire after eight hours or
  when the room stops. Reloading the page after expiry resumes the same
  session when the cookie is still valid, otherwise it asks for the current
  PIN if the House PIN is enabled. Up to 32 named participants are shown;
  duplicate names receive a stable numeric suffix. Guests can update only their
  own display name. The active roster drops clients after 45 seconds without
  authenticated activity; reconnecting with the still-valid session restores
  the same identity and nickname. Dormant identity retention is bounded and
  ends with session expiry.
- When the House PIN is enabled, five incorrect PIN attempts from one client
  are rate-limited. The PIN, session cookie and PIN-entry request are not
  written to SmoothCast logs.
- Every state-changing request checks the allowed Host and Origin and requires
  a per-session CSRF token. Queue entries are addressed by opaque short hashes,
  never by host filesystem paths. Guests cannot request arbitrary filesystem
  paths or arbitrary URL fetches. New media can arrive from uploaded files,
  shared libraries, or explicitly enabled, isolated link acquisition.
- On the trusted home LAN, being on the Wi-Fi is the invitation. When the
  optional House PIN is enabled it becomes the room authority. Use the room
  only on a trusted LAN, keep the desktop screen and any House PIN private, and
  close SmoothCast to stop the listener. There is no separate cloud account or
  room server.
- Uploads use sequential HTTP chunks of up to 8 MiB (the browser adapts between
  256 KiB and that maximum) with bounded 64 KiB server reads.
  **Add to the shared queue** is selected by default for every authenticated
  participant. It disables early casting, so a partial video is never offered
  to the receiver; the completed file is queued instead. Audio is always
  validated and queued, never cast directly. For videos, clearing the selection
  is an explicit play-now request and may start an early cast.
  Chunks are written as they arrive and fsynced at coalesced checkpoints (16 MiB
  or 5 seconds, plus finalisation); an interrupted chunk rolls back to its
  starting offset, and the browser resumes from the server's confirmed byte
  count. Multiple selected files upload sequentially with per-file progress; a
  retry resumes the current file before continuing the batch. The browser never
  reads the entire media file into memory.
- Uploads are staged in a mode-0700 cache directory with mode-0600 partial
  files. At most three transfers can be active and a 512 MiB free-space reserve
  is kept. Videos use the supported video suffixes. Audio accepts MP3, AAC,
  M4A, FLAC, Ogg, Opus, WAV and AIFF up to 512 MiB and 24 hours; SmoothCast
  probes the completed file and requires a readable audio-only stream before it
  enters Up Next. Audio is always queued and never early-cast. Incomplete
  transfers are discarded when the portal stops and stale partials older than
  24 hours are removed.
  Completed media files are retained because active/recoverable cast sessions
  may still read them.
- The dashboard reports transfer progress and supports cancellation. Keep the
  dashboard open to resume from the server-confirmed byte count if automatic
  retries are exhausted. A fully
  received and size-checked staged file is passed to SmoothCast's normal cast
  path, which performs server-side media probing, transcoding and device
  streaming.
- **Casting while a file is still arriving.** For a large upload of a
  progressively readable container (MKV, MPEG-TS, WebM, or a faststart MP4 whose
  index precedes its media data), SmoothCast starts casting as soon as a small
  buffer has been received, then keeps streaming the rest of the file to the
  instance automatically. The cast is transcoded to HLS (never direct-played),
  so the receiver is never handed a partial file. The staged path stays stable
  while the cast reads it, so the transfer never interrupts playback. FFmpeg
  reads the growing file at the playback rate, so the transfer stays ahead of
  the cast on a local network.
- Formats whose index is at the end of the file (for example a non-faststart
  MP4) cannot be probed or cast until they are complete, so they are cast from
  the finished file. If an early cast cannot start, the completed file is cast
  instead; no upload is lost.
- The headless daemon starts early in the same way on Cast receivers (#5510).
  A DLNA receiver waits for the finished file. If the receiver refuses the early
  start, the daemon casts the finished upload once, to the receiver the guest
  confirmed; a cast someone else replaced is never restarted.
- The Shared room card shows up to four active participant names and what
  connected clients are doing: each upload's
  name, progress, transfer rate, phase (receiving, casting while receiving, or
  received) and the client address. The browser shows the same state, including
  "Casting now" once an early cast has started.
- The listener binds only to a private RFC 1918 address chosen by SmoothCast;
  it never binds to all interfaces, a public address or a router port-forward.
  If no usable private IPv4 address is available, the card reports that the
  LAN portal is unavailable and does not show a PIN.
- SmoothCast checks for interface changes every 15 seconds. If its chosen
  address changes, the old listener and sessions are stopped, then a new URL
  and PIN are generated.

The portal uses plain HTTP for compatibility with ordinary local browsers.
Anyone who can reach the selected LAN interface can see the login page; with
joining open by default, anyone on that LAN can control playback unless the
House PIN is enabled. Use it on a trusted local network and keep the SmoothCast
screen and any House PIN private. Closing SmoothCast stops the listener.

## Verification

Portable tests exercise PIN creation, rate limits, authentication, open join
with and without the House PIN, Host/Origin
and CSRF checks, named presence, self-service rename, inactive roster expiry,
session reconnect/expiry, queue votes, queue actions,
resumable staged uploads, queue-only uploads, early-cast selection and fallback,
activity summaries, HTTP responses, and clean listener shutdown on loopback.
They do not verify reachability from a phone or another LAN host, nor real
transcoding of a growing file on a device.
The isolated GUI smoke checks that the shared-room card builds; real second-device
and physical playback-control checks remain device qualification.

## Mesh (on by default on a private LAN)

Full nodes on the same LAN discover each other and share a live inventory of
nodes, connected browsers and Cast/DLNA/browser targets (design:
[MESH_DESIGN.md](MESH_DESIGN.md), threat model: [MESH_SECURITY.md](MESH_SECURITY.md)).
Following the [trusted home LAN](VISION.md#trust-model-the-trusted-home-lan)
decision, the mesh is on by default: the always-on `sc_core` coordinator starts
it on any private interface — even from a bare ZIP download run with no install —
so new nodes and web clients join the house automatically. It binds only to
private, link-local and loopback addresses and is never reachable from outside
the home. Optional settings in `~/.config/cast-control/config.json`:

```json
{"mesh_enabled": true, "mesh_seeds": ["192.168.1.20"], "mesh_strict": false}
```

`mesh_seeds` are optional private addresses to contact when multicast is blocked;
`mesh_strict` only lets nodes already seen by presence discovery sync with you.
Setting `mesh_enabled` to `false` restores the previous behaviour: no sockets and
no threads. Paired browsers can read the live view at `/api/mesh` and
`/api/mesh/events` (Server-Sent Events). The mesh runs on its own thread and its
failures never affect playback or the portal; `mesh_service.MeshService.diagnostics()`
reports redacted health.

## Room event reconnects

Authenticated `/api/events` streams expose a random per-server `stream_epoch`
and monotonically increasing `epoch:sequence` SSE IDs. On reconnect, clients
may supply the standard `Last-Event-ID` header. SmoothCast replays available
events **for the authenticated participant only**, then always sends a complete
current snapshot. Missing, invalid, expired or previous-server IDs never block
reconnection; the fresh snapshot includes `stream_resync: gap`, `invalid` or
`restarted` when appropriate. The cache retains at most 128 state frames of
at most 64 KiB each globally; revoked and expired guests lose their history.
The existing `/api/status` polling fallback remains available.

## Joining and using the room (guest quick start)

The room is designed for **first-time guests**. Open the link shown on the
SmoothCast desktop host while connected to the same local Wi-Fi. You do not
need a separate account or app. Enter a display name and, **only if the host
has enabled it**, the six-digit House PIN. With an open room, the PIN field
disappears. After joining, the dashboard shows **Joined as your name** with a
**Change name** link to the room's name editor. This identity is returned by
the host, rather than taken from unsubmitted text in the browser. Room controls
affect the shared selected receiver and queue, not just the browser on your phone.

The dashboard is organised in the order a new guest needs it:

1. **Now Playing** — read the receiver, title and state; play/pause, seek,
   skip, stop or change the *receiver* volume. These affect everyone using
   that receiver.
2. **Find** — search host-shared films and music, filter available titles and
   browse libraries.
3. **Add files** — upload from your own phone/computer. **Add to Up Next**
   is checked by default and leaves the current playback uninterrupted.
   Audio is always queued. Unticking the option for video may start it early.
4. **Up Next** — vote, play an item now, make it next, move it up/down or remove
   it. Clearing the entire shared waiting list requires confirmation; it does
   not stop the current cast.
5. **Screens** — open the room's screen page on a TV, tablet or laptop to
   make that browser a separate playback target. Give the screen a name,
   enter the House PIN only if required, and tap **Start screen** to allow
   audio. Screen playback is independent of the host's TV or speaker.
6. **People** — view participants and recent activity, or change your name.
7. **More settings and network information** — optional lock-screen controls,
   wake lock, audio normalisation, other hosts and read-only receiver activity.

The connected dashboard also shows a copyable room link near the top. It
contains only the local address, never a PIN or session credential. When a
browser cannot use the clipboard on local HTTP, the link is selected for
manual copying instead of silently failing.

When a mesh is running, the section navigation adds **Network**. It is
hidden when mesh discovery is unavailable, rather than linking to an empty
panel. Network shows cooperating SmoothCast computers and the TV/speaker
targets they can reach. The expandable help explains Ready, In use, Not seen
lately and Can't be reached; the panel is read-only and does not start or
stop a cast. The **Screens** section has its own touch-accessible help and
only enables Play when a queued item is selected and the target responds.
Its controls and keyboard focus survive normal status polling, even when a
screen changes between Playing and Paused. Each command reads the latest screen
state, and a selection disappears safely if its queue item is removed. If a
screen disconnects while its controls have focus, focus returns to the Screens
heading instead of being lost. Rapid repeated taps are coalesced **per
screen** while a command is awaiting acknowledgement; other screens can still
receive commands independently. In-flight buttons remain focusable with an
accessible busy state. Replies from an expired session do not overwrite
messages for a newly joined room.

Mesh discovery runs one snapshot request at a time and cancels pending
requests when the guest leaves or backgrounds the tab. Late responses cannot
reopen the Network panel or event stream after room access changes.

Help is available **next to the relevant action** using touch-, mouse- and
keyboard-operable disclosure controls, with additional desktop hover titles.
These explain side effects and unavailable actions; tooltips are not required
to discover the main journey. The layout is one column on phones and a
two-column workspace on larger screens, using the existing light/dark colour
tokens. The web room remains entirely self-hosted and uses the existing
session, CSRF and command protocols.


## Upload resumption file-recognition safeguard

Browsers store only upload-session metadata in IndexedDB, not the selected
media bytes. When a visitor reselects a file after reconnecting, the browser
compares its name, size, modification time and a bounded file fingerprint before
continuing. New v3 fingerprints sample the first, middle and last 64 KiB (at
most 192 KiB read), keeping the browser responsive even for enormous media.
Previously stored v1/v2 fingerprints are still recognised. Older v1 calculations
have an 8 MiB maximum even if browser storage contains malformed metadata.

This is **accidental-substitution detection**, not cryptographic whole-file
verification. A file with changes only outside these samples may still match;
end-to-end SHA-256 checking for copies/transfers belongs to the transfer
integrity protocol (#569/#357). The server's sequential offset, ownership,
root containment and durable-write checks remain authoritative.

## Browser file-transfer throughput contract (issue #568, first slice)

- The room advertises an **8 MiB maximum chunk** in the upload-creation
  response. The browser uses that negotiated size and sends sequential
  `Content-Range` chunks. Existing 2 MiB clients remain supported.
- The server reads and writes chunks through a **64 KiB buffer**; it does not
  retain an 8 MiB upload body in memory.
- A successful PUT reports `received` (bytes written) and `committed` (bytes
  made durable). A coalesced **`fsync`** checkpoint runs once 16 MiB are
  unsynced or 5 seconds have passed, and finalisation syncs the remainder; see
  [upload architecture](UPLOAD_ARCHITECTURE.md). This does **not** yet provide
  guaranteed recovery after the host process restarts (#568).
- Validated upload PUTs have a bounded **30-second socket read timeout** for
  slower Wi-Fi; ordinary room requests retain their shorter timeout. A failed
  or interrupted chunk is rolled back to its last acknowledged offset.
- Speed-up depends on the storage device, RTT and Wi-Fi link. No throughput
  improvement is claimed without measured benchmarks (#573). Adaptive chunk
  negotiation and cross-restart durable offsets remain tracked in #568.


## Find: openly licensed torrents (issue #633)

The browser Find pane searches the house immediately, and the online sources about a second after typing stops (or at once with SmartFind or Enter). The status field `find_auto_search` carries the host's **Automatic search** switch; when it is off, only SmartFind, Enter and the source buttons search online. The host runs one search of each kind at a time: the page waits for its turn, and a search the page has dropped is stopped. A magnet search asks the Stremio-protocol addons the host installed in Settings; SmoothCast ships no torrent source of its own. The qualified local magnet worker must have curl installed. Each result is identified by its BitTorrent v1 infohash only: when a download is requested, torrent metadata is fetched for that infohash and validated by the existing acquisition inspector, and guest-supplied tracker and webseed parameters are discarded. Searching never starts a payload download. One addon failing does not fail the search; the page says the answer is incomplete. When no addon answers, that is reported as an error rather than an empty result. See [magnet discovery](MAGNET_DISCOVERY.md).

API references: https://archive.org/advancedsearch.php and https://archivesupport.zendesk.com/hc/en-us/articles/360004715251-Archive-BitTorrents.


## Desktop and web feature parity (#635)

The browser is a first-class room controller, not a reduced remote. Expose desktop media and playback capabilities through the existing authoritative snapshot and command dispatcher; do not add separate controllers or pollers. Fine transport controls now offer ±10-second seeking and mute without requiring a keyboard. Their existing command envelope carries the exact session and revision from the displayed snapshot, and the receiver-side capability checks remain authoritative. Command replay receipts (including errors and in-flight duplicates) are isolated by authenticated participant, client ID and command ID; identical browser-supplied IDs cannot suppress another participant's independent command.

Remaining parity work: chapter navigation using owned cached metadata; audit track selection, subtitle and audio timing, playback speed, repeat/shuffle/sleep timer, picture and audio processing, scrub thumbnails/preview, bookmarks and queue/library management. Host configuration and filesystem access must retain explicit owner control. Verify each feature on both surfaces against the same authoritative state and measure responsiveness via #630.

### Persistent Linux node listener repair

During explicit interactive installer maintenance, the installed versioned LAN
helper is offered before the persistent node is restored. Declining or failing
optional provisioning retains the numeric fallback; no unattended privilege
change or forced additional bounce is performed. Check the installed helper
without restarting the node or requesting elevated access:

```sh
python3 ~/.local/opt/smoothcast/setup/lan80_install.py --status
```

`ready` verifies the trusted executable and exact capability, not a live bind.
`capability_tool_unavailable` means the fixed-path capability utility could not
be used (on Debian/Ubuntu, check `libcap2-bin`). A successful live LAN probe is
still required. To authorise repair explicitly, run the installed helper script
without `--status` from an interactive terminal; the existing node retains its
bound port until a safe restart.


### YouTube queue metadata (#7795)

Native YouTube queue entries are immediately playable on a compatible Cast
target. Metadata is independent: the host reuses its trusted Find result
(title, channel, duration) and resolves pasted or recovered video identities
on the existing network worker. The qualified read-only extractor can return
exact public metadata; if unavailable, the isolated YouTube oEmbed endpoint
can supply title and channel. Missing runtime stays unknown. No credentials,
arbitrary URLs, download, or encoder are required.

The worker prepares canonical video thumbnails, reuses a bounded room-local
hot cache, and sends only opaque queue/image tokens in room snapshots. The
authenticated same-origin thumbnail endpoint serves prepared bytes only.
Removing an item or disabling external video metadata invalidates its pending
lookup and image access. Metadata failures do not delay queue acceptance or
playback. The compact accepted-row layout, theme tokens, existing controls
and hover/focus inspection are preserved. This hot cache is reconstructible
after restart; the queue checkpoint retains its original display-name hints.
