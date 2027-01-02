# SmoothCast Manual

**Product guide and technical reference | v2.9.x | 23 December 2026**

**Media, Automatically**

Text snapshot: [c6112848ed8f](https://github.com/gmanldn/smoothcast/commit/c6112848ed8f), the reconciliation of the annotated tag `v2.8.0` into develop (SemVer; the linked SHA identifies the reviewed release text). **Edition status:** the PDF and loopback screenshots were regenerated for the v2.9.x edition on 23 December 2026 from the develop build `v2.8.489` at [SHA 109bfc7e82371d3d7c878f5a483ac587773992e6](https://github.com/gmanldn/smoothcast/commit/109bfc7e82371d3d7c878f5a483ac587773992e6). The prose below describes the released 2.8.0; this prepared edition does not claim a 2.9 release or qualification. The `v2.8.0` tag carries the exhaustive qualification receipt (1592 tests); later develop commits are covered by the CI2 snapshot cycle. `main` publication is owner-directed. See [release flow](RELEASE_FLOW.md) and [platform evidence](PLATFORM_STATUS.md). The installed launcher starts or attaches to the GTK-free daemon and opens the web UI. Implemented means code exists; verified means recorded evidence; qualified means the applicable exact-build checks passed. Physical-device results are separate.

**Revision note (25 December 2026):** passages on the Live pane, volume and guest sound controls, the queue, Find, trackers, your own indexer, live transcripts, restarts, subtitles and SuperQuiz also describe behaviour implemented on develop at 1555b3d00, after 2.8.0. It is not qualified.

The 2.8.0 programme (#5056) is released as the annotated tag `v2.8.0`; 2.9.0 is now in development. Its goals include transfer recovery, seamless audio/subtitle synchronisation, richer media identity and artwork, receiver simulation, more capable mesh routing and reliable native packages. Individual source changes already on develop are distinguished from unqualified end-to-end outcomes.

## PART I — The experience

### Media, Automatically

*Your media on every screen in the house, and everyone in the room has a hand on the queue.*

![The SmoothCast web room on a laptop and a phone: Now Playing, transport controls and the shared queue](manual/hero.jpg)

SmoothCast is a media player, a casting engine and a shared room in one self-hosted product. One computer holds the media and runs the app. Every other device needs only a browser. There is no account, no cloud service and no app for guests to install.

- **Everyone joins, nobody installs.** Guests scan a QR code, type a name and are in. They add songs and films from their own phones, vote, reorder and control playback.
- **Every device is a target.** Chromecast and Google TV receivers, DLNA televisions and any browser appear in the same flow. Pick the media, pick the screen, press play.
- **It plays what you already own.** Compatible files travel untouched. Anything else is converted on the host for the screen you chose, with the sound and subtitles you asked for.
- **Built not to break.** Commands are sequenced and idempotent, a stale or double tap cannot skip a film, and a misbehaving phone, screen or receiver cannot interrupt what is playing.
- **It stays yours.** Everything runs on your own network and is never reachable from the internet. Free software under GPL-3.0-or-later, with every feature included.

| 0 | 1 | 8 | Automated |
| --- | --- | --- | --- |
| accounts, cloud services or guest installs | computer runs the app; every other device uses a browser | browser screens or speakers per room, beside your Cast and DLNA receivers | regression coverage without a television |

Sources: README.md; docs/PRODUCT.md; docs/VISION.md; LICENSE

### Elegance by design

*Elegance by design. Lightness by refinement. Excellence by proof.*

Our engineering philosophy takes inspiration from the Lotus approach to design: begin with the elegant solution, remove unnecessary complexity, and then improve performance through evidence. These are SmoothCast's own mantras, not quotations attributed to Colin Chapman.

> **Our design principle.** Start with elegance. Refine through simplicity. Optimise with evidence. Protect with Granite.

For you, this means common tasks should feel natural, advanced controls should be easy to discover, and the software should do less unnecessary work rather than demand a faster computer. A media player should not take over your television merely to inspect a file. A distributed room should have clear ownership, truthful progress and predictable recovery.

#### Granite 1 — reliability that compounds

- Elite engineering is the baseline; excellence must be demonstrable.
- Define good. Prove the failure. Implement good. Try to break good. Protect it forever.
- Development velocity must compound engineering quality, not accumulate fragility.
- Preserve what matters, prove what changes, and never let lost context become silent technical debt.

We test observable outcomes before implementation, deliberately introduce realistic defects to check the strength of our tests, and preserve working behaviour as the product evolves. Simplicity does not mean fewer safeguards: resilience, privacy, compatibility, accessibility and observability are essential. No finite suite proves that defects cannot exist.

Sources: [Granite 1 — engineering doctrine](GRANITE_1.md); [architecture and lifecycle](MESH2_LIFECYCLE.md)

### Up and running in minutes

*The native setup path prepares the runtime for you.*

![The join page: a name, three steps and no account](manual/join.jpg)

#### Install and open

Download and extract the official source archive. On Linux run `bash setup/linuxsetup.sh`, on macOS run `bash setup/macsetup.sh`, and on Windows double-click `SmoothCast.bat`. These entry points acquire Python 3.10+ if needed, prepare an isolated runtime and register the installation. Once Python is available, `python3 sc.py` (Windows: `py -3 sc.py`) starts or attaches to the installed daemon and opens its web room. Setup needs network access and may request native package-manager approval for media dependencies. Default folders are `~/.local/opt/smoothcast`, `~/Applications/smoothcast` and `%LOCALAPPDATA%\\Programs\\smoothcast` respectively; explicit custom destinations are preserved. `python3 sc.py --version` reports the selected version without starting playback. For an explicit clean reinstall use `python3 sc.py --clean`: it first verifies official develop, replaces the application runtime and preserves settings and media. See [setup instructions](../setup/README.md).

#### Try it without a television

`python3 sc.py --demo` starts the real app in a throwaway profile with generated sample media and an in-process fake Chromecast. It is loopback-only, never contacts a real receiver or your settings, and deletes everything when you quit.

#### Play something

Choose **Open media**, preview the film, pick a receiver from the menu above **Cast to TV**, and press it. If your receiver is missing, check that it really supports Google Cast or DLNA and shares a reachable network with the computer; an ordinary Wi-Fi television is not necessarily either. A Google Cast receiver can also be added by its private IP address.

#### Invite the room

The invitation is the last row of **Now Playing** in the **Live** pane: the address, **Copy link** and a small QR code. Press the code to enlarge it for the room. Anyone on the same Wi-Fi scans it, enters a name and joins. The terminal also prints the room address at launch. Where the computer allows it, the short address `http://smoothcast.local/` works with no port number; otherwise the numeric address always does (see *A private address that is easy to say*).

> **Status today.** Linux is the working reference platform for managed updates. Windows and macOS have native setup and packaging paths, but their full managed-update lifecycle and physical receiver interoperability are not established. Evidence is specific to the tested version, OS and scenario.

Sources: README.md; setup/README.md; docs/PLATFORM_STATUS.md

### A room that belongs to everyone

*Film night and party playlists, without passing one remote around.*

![Shared Up Next in the web room: vote, play now, move or remove](manual/queue.jpg)

#### Join in one step

The host shares a link such as `smoothcast-lounge.local`, the stable `smoothcast.local` entry name, or a QR code that contains only the address. If the room is not on the default web port, the page you reach through `smoothcast.local` redirects to it. Being on the home Wi-Fi is the invitation: joining is open by default and asks for a display name once. If people you do not trust use your Wi-Fi, switch on the six-digit **House PIN** in Preferences.

#### Build Up Next together

Everyone can add music and films, vote, play now, play next, move items earlier or later, and remove them. Votes are a visible signal and never silently reorder the queue. Clearing Up Next asks for confirmation and never stops the film that is already playing.

#### What plays next

- When a YouTube video from the queue ends, the next queued item follows even if **Autoplay next queue item** is off. Other films and music follow when it is on (the default). Existing saved choices are retained. With nothing left, the YouTube app is closed so that it does not pick its own.
- After a YouTube video loads, SmoothCast asks the TV's YouTube app to switch its own autoplay off. The request is best-effort and the TV sends no receipt. SmoothCast never switches it back on, so it may stay off when you next use YouTube on that TV.
- Items added to play next keep the order in which they were added.
- If the queue's own next item is refused, it is skipped and the one after is tried, giving up after three failures in a row. Something you played yourself is reported, not skipped.
- Removing the playing item does not strand **Next**: it goes to whatever followed it.

Limits: following relies on what the TV reports. If another app or video takes over the TV, the queue does not advance. A video whose length SmoothCast does not know and which lasts 60 seconds or less could be an advert, so the queue will not move on from it by itself.

#### Stay in step

The Room pane shows who is here as live cards, what is playing, where it is playing and a feed of recent activity. If the connection to the host drops, the page says **Reconnecting** and keeps showing the room as it was, with the time of the last update, instead of going blank. Controls that cannot reach the host say so and are not sent. Play, pause, seek, skip, stop and receiver volume work from any phone. If two people edit the queue at once, the later edit is refused and the page refreshes rather than guessing. A request that is waiting or refused is never shown as done.

#### The host stays in charge

The room and its queue belong to the running per-user daemon. The host can rename the room, sign everyone out, turn guest screens off and decide which folders are shared. Up to 32 named participants are shown, and sessions last eight hours or until the room stops.

Sources: docs/LAN_PORTAL.md; docs/PRODUCT.md; src/portal.py; src/portal_room.py

### Your phone is the remote

*The browser room is a first-class way to run the evening, not a cut-down companion.*

![The web room on a phone](manual/phone.jpg)

The room is one responsive page served by the host with local interface assets. It is the primary interface on phones and larger screens; there is no native-window fallback. It follows your light or dark preference and honours high-contrast and reduced-motion settings. If you cannot change the reduced-motion setting on your device, Settings → **This browser only** has a **Reduce motion** toggle that calms the splash, level meters and playhead in that browser only.

| Pane | What it is for |
| --- | --- |
| **Live** | Now Playing, the selected target, transport, ±10 s, mute, subtitles, picture and volume, plus one place to cast or add media |
| **Queue** | The shared Up Next: vote, play now, play next, move, remove, and add files or links |
| **Find** | Searches shared libraries, YouTube and the host's torrent sources together, as you type or with SmartFind |
| **Media** | One pool of everything this room knows about: shared libraries, earlier uploads and unfinished shares |
| **Mesh** | A live map of this room, nearby SmoothCast computers, receivers, transfers and network health |
| **Screens** | Turn any browser into a screen or speaker and control it |
| **Room** | Who is connected, recent room activity, and an *Around this room* survey of nearby SmoothCast computers, receivers and, for the host, other devices on the network |
| **Settings** | Your name, lock-screen controls, keep-awake, and the host's playback preferences, one section at a time |

#### More than transport

From the browser you can choose the soundtrack, pick an embedded subtitle track, toggle captions, nudge subtitle timing, fix lip-sync in 50 ms steps, jump between chapters and adjust brightness, contrast, saturation and hue. Each control appears only when the current film and receiver can honour it.

#### On the Live pane

- **Paste a link.** A box under Now Playing takes one YouTube video or magnet link; it is added at once, or press **Add** if you typed it, and it goes to Up Next. Downloading needs the host's acquisition setting and a qualified worker.
- **Skips.** **−10 s** and **+10 s** sit under Previous, Play / pause, Stop and Next. Each browser can choose 5, 10, 15, 20, 30 or 60 seconds in Settings.
- **Looper.** A fold-out holding **−30 s** and **+30 s**, **Picture**, and chapter and soundtrack pickers when the film offers them.
- **Floating bar.** While something is playing, paused or buffering, **Prev**, **Stop** and **Next** stay in reach on every pane for anyone allowed to change playback. They act exactly like the Live pane buttons.
- **Captions.** For a YouTube video that SmoothCast is playing on the TV, **Smart Subtitles** → **Toggle captions** asks the TV to show or hide them. The TV sends no receipt, and a video may have none.

#### Live transcript for YouTube

While a YouTube video is casting, the host can open **Smart Subtitles** and press **Start transcript**. SmoothCast then fetches YouTube's own caption text, without downloading audio or video, and shows it on the web page; guests can read it. It is never translated or burned into the TV picture. It needs **Look up external video duration** (on by default), link isolation set up and yt-dlp. This is an unofficial fetch: YouTube offers no official interface for it, its terms restrict such access, and it may stop working.

#### Settings you can find

Settings has a sticky sub-navigation: choose a section and only that section shows, with a selector in place of the sidebar on narrow screens, and a filter to find a setting by name. A ratchet test fails if any setting loses its place in the catalogue.

#### Around this room

The Room pane's survey combines the receivers SmoothCast already knows, the other SmoothCast computers and, for the host only, a light scan of the local subnet marked **On the mesh** or **Seen on LAN**. Guests see only computer and receiver names and types, never an address. The scan is a few pings a second at most, on your own private subnet and never wider than a /24, is skipped while a cast is starting or the machine is busy, opens no port, never records a hardware address, and can be switched off by the host. Results expire after ten minutes.

#### Honest feedback

The header always shows the build that is actually running. Taps show a waiting state until the host answers, and a compact transfer status stays visible as you move between panes. Dragging the volume slider sends at most one request every 150 ms and commits the final value on release. Volume and mute work for Cast and DLNA receivers with the state the receiver acknowledged.

The **TV or speaker volume** slider and mute change the television's or speaker's own volume, for host and guests. The host has no limit. Guests can set at most 60%; if the TV is already louder than that, a guest can only turn it down. They work before the first cast, the slider shows the level the TV reports (including changes made with its remote), and an unreported level reads as unavailable. Mute is shown in Now Playing. Nothing sets a volume on cast start, page load or reconnect.

Guests can also change the sound controls in the Audio pane (tone, compressor, dialogue and language settings). Every other host setting stays host-only.

**Who can do what.** Guests can use each room action in this table, with or without the host computer's browser open; a removed guest or someone who has not joined can use none of them. The 60% volume limit above still applies.

| Action | Host | Guest | Removed guest | Not joined |
|---|---|---|---|---|
| Play or pause | Yes | Yes | No | No |
| Stop | Yes | Yes | No | No |
| Seek | Yes | Yes | No | No |
| Audio track | Yes | Yes | No | No |
| Subtitle track | Yes | Yes | No | No |
| Picture | Yes | Yes | No | No |
| Volume | Yes | Yes | No | No |
| Mute | Yes | Yes | No | No |
| Next in queue | Yes | Yes | No | No |
| Previous in queue | Yes | Yes | No | No |
| Play a queue item now | Yes | Yes | No | No |
| Remove a queue item | Yes | Yes | No | No |
| Move a queue item | Yes | Yes | No | No |
| Play a queue item next | Yes | Yes | No | No |
| Clear the queue | Yes | Yes | No | No |
| Vote for a queue item | Yes | Yes | No | No |
| Add a search result to Up Next | Yes | Yes | No | No |
| Play a search result now | Yes | Yes | No | No |
| Subtitle timing | Yes | Yes | No | No |
| Toggle captions | Yes | Yes | No | No |
| Audio timing | Yes | Yes | No | No |
| A–B loop | Yes | Yes | No | No |
| Recover a failed cast | Yes | Yes | No | No |
| Normalise audio-only tracks | Yes | Yes | No | No |

> **Status today.** The browser is a client of the headless service. Local preview and room/device playback have distinct control paths. Available controls depend on session authority, media and receiver capabilities; former GTK menu and preference descriptions are historical, not operating instructions.

Sources: docs/LAN_PORTAL.md; docs/WEB_DESKTOP_PARITY.md; src/portal.py

### Bring media from your phone

*No cables, no USB sticks and nothing for the guest to set up.*

#### Add it to the queue

Choose audio or video from your device. **Add to Up Next** is the default, so nothing that is playing gets interrupted. Several files upload one after another with per-file progress. Audio is always checked and queued, never cast directly.

#### Upload and cast now [unique]

For a video you want on the TV straight away, choose **Upload & Cast Now**. SmoothCast names the receiver and asks you to confirm before a single byte is sent. That target is pinned to your upload; if someone changes the receiver meanwhile, the cast is refused rather than quietly redirected. A suitable video can begin playing while the rest of the file is still arriving.

#### Always know where you are [unique]

The page shows bytes the host has acknowledged, a percentage, measured speed and an approximate time remaining. Pause, resume or cancel at any time. After a dropped connection, reselect the same file and the transfer continues from the host's confirmed offset; a different file is recognised and refused.

#### The host is protected

Uploads land in private staging with a free-space reserve. A full disk, a changed target or a lost connection produces a plain explanation and a retry that works.

> **Status today.** 100% of bytes means the file has arrived, not that the TV is playing it; the room reports those steps separately. Keep the page open while a transfer runs. Resuming after the host app itself restarts is not yet wired end to end.

Sources: docs/WEB_TRANSFER_JOURNEY.md; docs/UPLOAD_ARCHITECTURE.md; src/portal_uploads.py

### Find & Play

*Your own shared collection comes first. Pause for a second and Find also asks the online catalogues.*

#### The house library

Search the folders the host has chosen to share, by title, artist or type, and add results to Up Next. When several SmoothCast computers are on the network, each shares its own library and keeps a read-only copy of the others' catalogues, so search stays instant and keeps working when a machine is asleep.

#### One Find, three discovery routes [unique]

Type a title. The shared libraries are searched as you type. When you stop typing for about a second, and the title has 3 or more characters, Find also searches YouTube and the host's installed addons; **SmartFind** or Enter does that at once. One line under the search box says what is being searched and what was found. **YouTube** and **Magnet** search one source on their own.

Online searches send your words to those providers, including searches that start after a pause. Links, and filters such as `artist:name`, are not sent. To keep a source out, untick it behind the information button. The host can turn off **Automatic search** in Settings, **Torrent sources and trackers**, **Lists and automatic search**; then only SmartFind, Enter and the source buttons search online. Discovery requires a qualified search worker, and downloading is a separate, explicit action.

Results come in one order: what your shared libraries already hold, then magnet videos, YouTube, music and books. Each list starts with the first 10 rows. **Show more** reveals the rest of what was found, and the list says when it ends. A source that had nothing takes one short line.

**More YouTube results** adds further videos, up to 600 ranked entries, though YouTube usually runs out first; deeper pages take longer. Live and upcoming streams are left out.

A magnet search asks each installed addon once. The page shows at most 50 results and says when one of the addons did not answer; search again to ask it again.

#### Where magnet results come from

Magnet results come from **addons**, the same ones Stremio uses. SmoothCast ships no torrent source of its own. One kind of addon names the film or show; Cinemeta, Stremio's own, is installed from the start. The other kind lists the torrents for that title, and Find needs at least one of those before a magnet search returns anything. SmoothCast does not choose or check what an addon lists, so make sure you may use anything you pick. A search that names an episode, such as `Show name S02E05`, asks for that episode; a show with no episode named is asked for its first episode, which is also where season packs are listed. Nothing is downloaded until you add a result to the queue. When a search names a show, choose a season and episode above the results and press **Find episode**.

#### Copying and pasting magnets

Results can be copied as canonical magnet links even when no torrent download worker is available. A seed count this computer measured on your own trackers is shown as tracker-reported; otherwise the addon's own figure is shown, labelled as reported by the addon. A public BitTorrent v1 magnet can also be pasted directly when a torrent-capable worker is available.

#### Magnet settings

The host's Settings page **Torrent sources and trackers** has two groups: where results come from, and how downloads find people. **Search with Prowlarr**: if Prowlarr is installed on the SmoothCast computer, SmoothCast finds it and connects it by itself, and follows it if its key or port changes. The page shows one line, such as "Prowlarr found on this computer and connected. 6 torrent sites", with **Turn off** and **Remove**; once you turn it off or remove it, it stays that way until you press **Turn on** or **Connect**. Some installs need one press of **Connect** first. **Do not use it** puts a notice away when you do not want that Prowlarr. If something is missing, the page says the one thing to do next: paste the key, add a torrent site in Prowlarr, start Prowlarr, or get it from prowlarr.com. **Choose torrent sites** picks the sites to search (at most 16 in one search). For a Prowlarr on another computer, or Jackett and other Torznab apps, open **Prowlarr is on another computer, or you use Jackett**, paste the address and API key, and press **Test and save**. SmoothCast does not search your network for Prowlarr, install it, or add torrent sites to it. Everyone in the room can search through them; only the host sees the address and the site names, and the key is never shown again. **Search reviewed open films** finds four Creative Commons Blender films (Big Buck Bunny, Cosmos Laundromat, Sintel and Tears of Steel) with no addon installed; switch it off and webtorrent.io is never asked. **Add-ons**: paste an addon's install link (it ends with `/manifest.json`, or starts with `stremio://`) and press **Add**; each addon can be switched off, removed or tested (**Test** checks that its manifest answers right now; it does not run a search), and up to 16 can be installed. An install link can hold your own key, so guests never see it. **Trackers** is one box for up to 100 addresses: paste lines, comma- or space-separated lists, or whole magnet links. Repeats are merged and refused lines are named with the reason. Every tracker you save is given to each download, ordered by measured peers and speed where measured, followed by any trackers the addon listed for that torrent. HTTPS is preferred. UDP trackers need an explicit port and cannot be measured from this computer, so they show as not measured. Private addresses, sign-in details and address parameters are refused, and each tracker learns your IP address and the torrent you chose. **DHT** finds peers without a tracker and is on by default. **Maximum search results** is 1 to 50. Restore defaults brings back the bundled public trackers (a mix of UDP, HTTP and HTTPS; only the HTTPS ones can be measured); an explicitly empty list stays empty until you do.

#### From request to ready

Every acquisition appears in the room feed with real progress: resolving, downloading, verifying, queued. It never takes over the current receiver, and it enters Up Next only after the complete file has been validated.

> **Status today.** External acquisition is off by default and never runs outside an isolation launcher that has passed SmoothCast's own attack test. The reference Linux sandbox supports YouTube but refuses BitTorrent peers, and live provider qualification on native installs is still open (#588). Licence metadata is not legal verification: acquire only media you are entitled to.

Sources: docs/LAN_PORTAL.md; docs/LINK_SANDBOX.md; docs/MESH_SEARCH.md; docs/MAGNET_DISCOVERY.md; src/link_acquisition.py; src/magnet_sources.py; src/portal.py

### Every screen has a role

*Televisions, speakers, tablets and spare phones all become places to play.*

#### Google Cast

Chromecast, Google TV Streamer, Google TV and Android TV receivers, televisions with Google Cast built in and compatible Nest displays are discovered automatically. If discovery is blocked, add the receiver by its private IP address.

#### DLNA and UPnP (beta)

Televisions that advertise a DLNA MediaRenderer appear in the same menu. Compatible MP4 plays directly, compatible MKV is repackaged, and anything else is prepared before playback begins.

#### Any browser is a screen

Open the room's `/screen` page on a TV browser, tablet or laptop, name it and tap **Start screen** once to allow sound. From any phone, pick a queue item and send it there. The screen then follows the queue, skipping anything it cannot play. Use a phone with headphones as a private speaker.

#### Screens never fight the TV

A browser screen is an independent target. Controlling one never stops, replaces or takes over the host's own Cast or DLNA playback. A room can run eight screens at once.

#### An idle TV invites people in

The room publishes a 1920×1080 join slate with the room name, QR code and address, ready to show on a screen nobody is using.

> **Status today.** Browser screens play independently; they are not synchronised multi-room audio. A browser plays what it can decode and the host converts the rest in software. AirPlay and Miracast are not implemented and DRM-protected media is not supported. DLNA has automated protocol tests but has not yet been verified on a physical television.

Sources: README.md; docs/LAN_PORTAL.md; docs/DEVICE_COMPATIBILITY.md

### The player puts the film first

*Preview, inspect and choose before you hand playback to another screen.*

#### Preview and scrub

Open a film to inspect its available duration, tracks and artwork. Local preview is separate from room playback and must not send a cast command. Use the explicit device playback action when you want to play on the chosen receiver. The timeline offers scrub previews where available. Artwork enrichment preserves decoded artwork and pending retry state for the same authenticated media identity; a changed session cannot reuse its predecessor's pixels. Missing artwork or duration is unknown, not proof that a provider returned a match. The further consent and compact Live layout work (#5291) is not claimed qualified here.

#### One timeline

The seek bar always shows the film's own time, through pauses, seeks, conversions and 0.5×–2× playback speed. You never see a converted stream's private clock.

#### Find your place

Chapters appear with their titles. Bookmarks save named positions and survive a renamed or moved file, because they are tied to the film's content rather than its path. Films resume where you left them, and an explicit jump to the start always wins.

#### Queue, playlists and sleep

Guests share playback speed, the sleep timer, bookmarks and queue shuffle from **Playback for everyone** in their settings. Clearing bookmarks, opening recent files and loading or saving playlist files on the computer stay with the host; a guest opens their own playlist file on the Find page instead.

Search the queue with **Ctrl+F**, reorder by drag or arrow buttons, loop one title, and save or load the order as an M3U playlist. A sleep timer (15 to 60 minutes) fades a Google Cast receiver's volume down before it stops, then restores it.

#### At home on the desktop

Media keys and the desktop media widget control owned playback on Linux through MPRIS2. The web interface adapts to the available viewport, with local preview isolated from room shortcuts. Native tray, notifications, global shortcuts and desktop drag/drop are retired; use the web room.

Sources: README.md; docs/CHAPTER_NAVIGATION.md; docs/SPARSE_THUMBNAILS.md; docs/SUBTITLE_SCRUB_PREVIEW.md

### Hear the words. Feel the film.

*Sound shaped for real rooms, quiet evenings and action scenes that drown the dialogue.*

#### Original

Keeps the film's own sound profile when you want no dynamic processing. The delivery path may still convert the format or mix down to stereo, so Original is not a promise of bit-perfect passthrough in every mode.

#### Dialogue

Compression and limiting keep speech audible over action. There is no automatic loudness boost; if a film is still too quiet, raise the **Dialogue loudness boost** setting. On 5.0, 5.1, 6.1, 7.1 and quad soundtracks the centre channel is lifted about 5 dB over the standard mix, the surrounds are lowered and the LFE is dropped, with no clipping.

#### Night

Stronger compression for late, low-volume viewing, so a whisper and an explosion sit closer together.

#### See it working

Live segmented meters show input level, output level and gain reduction, moving smoothly rather than flickering. A master meter shows how close the output is to full scale.

#### Loudness and lip-sync

Optional EBU R128 normalisation targets −16 LUFS for programmes or −18 LUFS for albums with a −1.5 dBFS true-peak limit. If sound and picture drift, nudge the audio in 50 ms steps, up to ±5 s, remembered per film. None of this touches your computer's system volume.

> **Status today.** Processing applies to converted audio; direct play passes sound through untouched. DLNA currently uses the original profile, apart from the dialogue-weighted downmix on known surround layouts.

Sources: README.md; docs/WEB_DESKTOP_PARITY.md; src/streamer.py

### Picture, formats and subtitles

*Keep the library you have. SmoothCast adapts it to the screen.*

#### Formats

Video in MKV, MP4, M4V, MOV, WebM, AVI, MPEG-TS, MPEG and WMV containers; audio in MP3, AAC/M4A, FLAC, Ogg, Opus, WAV and AIFF. H.264, HEVC, VP9 and AV1 video and AAC, AC-3, E-AC-3, DTS, Opus and FLAC audio can be converted where your FFmpeg build decodes them.

#### Adapt instead of giving up

Compatible media is sent as it is. Otherwise SmoothCast converts to H.264 and AAC for the receiver. A quick background benchmark chooses a quality tier your computer can sustain, dropping to 720p on slower machines, and you can override it. HDR10 is tone-mapped to SDR so colours are not washed out.

#### Make the picture right

Brightness, contrast, saturation and hue, with neutral defaults and a preset remembered per film. Rotation and aspect-ratio overrides (fit, fill, crop). Optional automatic black-bar cropping and deinterlacing, with a **Check this film** preview of what each would do.

#### Subtitles done properly

Load SRT, WebVTT, TTML, ASS or SSA files; same-name sidecars are matched automatically. Choose embedded text tracks, or PGS, VobSub and DVB bitmap tracks. From the web room, a film cast from the host computer has its subtitles drawn into the picture: a file beside the film loads according to the subtitle setting, embedded tracks can be chosen under **Smart Subtitles**, and choosing **Subtitles off** or another track restarts the picture at the same point (a paused film stays paused). Shift their timing by up to ±30 s, and pick a large, high-contrast or raised style. Language preferences choose the right audio and subtitle tracks for every film, with separate handling of forced captions.

> **Status today.** Converting needs a capable host: on a small laptop, software HDR tone-mapping can run slower than real time. A DLNA film that needs conversion is fully prepared before it starts. Subtitle placement, HDR appearance and bitmap captions have not been qualified on physical receivers.

Sources: README.md; docs/HDR_TONEMAP.md; docs/PICTURE_ADJUSTMENTS.md; docs/LOW_END.md; src/portal_uploads.py

### One house, one mesh

*Several SmoothCast computers become one coherent view of the home.*

#### They find each other

SmoothCast computers on the same private network discover one another automatically and share a live inventory: which machines are up, who is connected, and which televisions, speakers and screens each can reach. A machine that closes cleanly disappears from the map at once; a crashed one is detected within seconds.

#### One library across the house [unique]

Each computer shares the folders its owner chose. Any of them can serve a shared file to another by streaming byte ranges, resuming at the exact offset if the link hiccups. Absolute paths never leave the machine that owns the file.

#### Watching is not controlling

The mesh observes. Seeing another computer or its receiver never sends a command, changes ownership or restarts a session. Each room keeps its own queue and its own receiver.

#### Where it is going

One house, one queue: any phone drives any room, files flow to wherever they play, and machines sleep, wake and update without interrupting a film. The 3.0.0 design adds a negotiated room-authority protocol with quorum and fenced receiver ownership.

> **Status today.** Discovery, membership, replicated inventory, shared-library search, range streaming and the live mesh view are implemented and on by default on a private LAN. Coordinated multi-node rooms, automatic route selection, graceful handoff and wake-on-demand are design and roadmap, not shipped behaviour. Handing downloads to another node exists behind two settings that are off by default.

Sources: docs/MESH_DESIGN.md; docs/MESH_PROTOCOL.md; docs/MESH_AUTHORITY.md; docs/VISION.md

### Built not to break

*The evening should survive a flaky phone, a busy receiver and an impatient thumb.*

#### One owner at a time

The local daemon owns the queue and its authorised receiver. Every web action carries the session and revision it was based on; stale, replayed or conflicting requests are rejected. An identical retry returns its original receipt instead of acting twice.

#### Check first, then act

Before a new cast replaces the one that is playing, SmoothCast checks FFmpeg, the file, the chosen tracks and the route to the receiver. A failed check leaves the current film running.

#### Recovery screen

If the web room itself cannot reach the host, the recovery screen says what happened and for how long, offers the direct numeric address, and offers restart and repair options for the service. It never starts playback or restores guest sessions; guests rejoin on the current settings.

#### Recovery in one tap

When a cast or seek fails, your place is kept and the most useful next step is offered as a single button: **Try again**, **Convert and retry**, or **Continue on** another receiver. A combination that has failed twice is not offered again.

#### It learns your receiver [unique]

After two confirmed refusals of the original file by the same receiver, SmoothCast prefers conversion for that kind of file; three confirmed successes restore direct play. Only what the receiver actually reported counts as evidence.

#### Errors in plain words

Sixty-one catalogued failures each have a stable code, a plain message and ordered steps to try. Raw exceptions and file paths stay in the private log.

#### A clean start, every time

A new launch recovers a crashed session before opening or attaching to the web room, stopping only SmoothCast's own verified leftovers. The queue comes back after a restart. After a short restart (under 10 minutes), a queued YouTube video still on the same TV is followed again without loading it a second time; if it finished meanwhile it is held, and **Next** carries on. A file added through the web room that was playing resumes from its saved place only within 30 minutes and only when the TV is shown to be free. When SmoothCast cannot be sure, it sends the TV nothing.

Sources: docs/CAST_RECOVERY.md; docs/RECEIVER_LEARNING.md; docs/ERRORS.md; docs/INVARIANTS.md

### Your media stays yours

*Private by architecture, and plain about where the boundary is.*

#### Local by default

SmoothCast is self-hosted. There is no account, no cloud relay and no tracking. The room binds only to a private address on your own network, never to all interfaces, and SmoothCast never opens a port on your router.

#### A private address that is easy to say

Each room takes the first free port from TCP 666 upward (667–675 on a collision), then 8080–8089, then any free port, and always shows its real address. On Linux, `smoothcast.local` with no port needs a small root-owned helper that only ever binds port 80 and 666–675. SmoothCast never elevates itself: the helper is installed only with your explicit consent during an interactive install, and if you decline, the numeric address keeps working. Choosing a port yourself is respected.

#### A trusted home network

SmoothCast assumes the people you gave your Wi-Fi password to are welcome. What it still defends against is the internet: a hostile web page in a guest's browser cannot drive your TV, because every change needs the session cookie, a per-session token and a matching Host and Origin.

#### Only media, never the filesystem

Guests see opaque queue IDs, never file paths. They cannot request arbitrary files or make the host fetch arbitrary URLs. Shared folders are chosen by the host and only those are served.

#### Know the limits

The room uses plain HTTP, not end-to-end encryption, so anyone on the same network segment could observe it. A House PIN limits who can join; it is not a substitute for network isolation. On shared office, student or guest networks, put SmoothCast on its own VLAN or do not run it there.

#### SuperQuiz

**SuperQuiz**, an easter egg in Settings, needs no sign-in or PIN. The computer that holds `smoothcast.local` also publishes `superquiz.local`: `http://superquiz.local/` leads to the quiz, and only the quiz answers under that name. It needs mDNS on the client, and on Linux the same port-80 helper as `smoothcast.local`; if port 80 is unavailable, open `http://superquiz.local:666/`. If another device already answers for the name, SmoothCast leaves it alone. Once someone uses the quiz, SmoothCast may fetch more questions from public question services in the background. This is on by default. Only a browser on the computer running SmoothCast can turn it off or on, with the page's **Live sources** switch; setting `SMOOTHCAST_SUPERQUIZ_ONLINE=0` forces it off.

#### Nothing phones home

Customer media and usage data are not sent to a cloud analytics service. The launcher and updater check official source availability; optional external media providers receive the requests required for their features. Diagnostic exports are local and redacted; private developer telemetry is a separate explicitly enrolled tool, not a customer default.

Sources: docs/VISION.md; docs/PORTAL_THREAT_MODEL.md; docs/MESH_SECURITY.md; docs/TELEMETRY.md

### When something does not work

*Good software helps you recover instead of making you guess.*

| What you see | What to try |
| --- | --- |
| Receiver not listed | Confirm it supports Google Cast or DLNA and is switched on. For Google Cast, add it by private IP. Guest-network isolation, VPN routing and firewalls can block discovery. |
| Guest cannot open the room | Use the numeric address and port from the Room tab; `.local` names are blocked on some networks. Check both devices are on the same Wi-Fi. |
| Media will not play | Follow the recovery button on the error. Try another audio track or remove a transform. Check FFmpeg is 5.0 or newer: `ffmpeg -version`. |
| Upload stalls | Keep the page open. Open the transfer monitor for the last offset the host confirmed. Check free disk space on the host. |
| Browser screen is silent | Tap **Start screen** once; browsers block sound until you do. |
| Version looks old after an update | A running app keeps the code it loaded. Finish playback, quit and relaunch. The header shows the build that is really running. |
| You need to report a problem | Use the diagnostics command `smoothcast --diagnostics`. Review the redacted bundle before sharing it yourself. |

Sources: README.md; docs/ERRORS.md; docs/WEB_TRANSFER_JOURNEY.md; docs/UPDATE_ARCHITECTURE.md

### Where SmoothCast stands today

*An honest account of what is built, what is checked and what still needs real hardware.*

| Area | Status (9 December text review) |
| --- | --- |
| Headless web player, Google Cast casting, audio processing, subtitles | Implemented on Linux, the working reference platform; physical receiver evidence separate |
| Shared web room, uploads, Up Next, browser screens, Room survey, Settings navigation | Implemented; verified by loopback tests and an opt-in headless-browser journey |
| Portless `smoothcast.local`, automatic 666-series ports | Implemented on Linux with an explicit-consent helper; native check from a second device pending; macOS and Windows unqualified |
| Headless daemon as the default launch, GTK removal | Implemented (#2007); qualified in the `v2.8.0` tag receipt |
| DLNA / UPnP playback | Beta; automated protocol tests only |
| Mesh discovery, shared library, range streaming | Implemented; on by default on a private LAN |
| YouTube and open-torrent acquisition | Implemented; off by default; live provider qualification open (#588) |
| macOS and Windows | Native setup/packaging paths implemented; inspect exact-run evidence; physical playback unverified (#209) |
| Windows MSI | Unsigned CI artefact; historical hosted lifecycle pass at v2.3.567; not evidence for this head |
| macOS disk image, Flatpak | Unsigned DMG build path; experimental Flatpak recipe |
| Debian native package | Assembly helper implemented; native Debian 13 amd64 lifecycle and qualified availability still open (#5163–#5166) |
| Web-only updates of installed copies | Managed Linux staging and guarded automatic activation implemented; uninterrupted playback across every update is unverified |
| Media enrichment and mesh routing | Authenticated cover retention, bounded retries and finite-media buffer forecasting implemented; universal metadata completeness and seamless mesh failover remain unverified |
| Isolated cast agent that survives updates | Design awaiting owner approval (#3989); not shipped |
| Multi-node rooms, handoff, synchronised rooms | Designed for 3.0.0; not shipped |
| Physical receivers | No verified device rows are recorded yet (#208) |

At this review develop is v2.8.x and `v2.8.0` is the qualified release tag. The 2.9.0 engineering programme is in progress. Automated checks use fake receivers, synthetic media and loopback networking. They establish only the exercised behaviour, not your television. This guide is not a release certificate or a benchmark ranking.

Sources: docs/PLATFORM_STATUS.md; docs/DEVICE_COMPATIBILITY.md; docs/PACKAGING.md; docs/VISION.md

## PART II — Technical reference

### Architecture and authority

*Runtime boundaries, ownership and failure containment.*

#### Runtime

Python 3.10+, FFmpeg 5.0+ (`ffmpeg`, `ffprobe`, `ffplay`) and the Cast backend. GTK is not a runtime requirement. The web room uses only the Python standard-library HTTP server; no web framework is added. The page, styles and scripts are served locally with no external assets.

#### Thread ownership

The daemon owns receiver, queue and room authority. Web actions pass through the owner scheduler; bounded worker domains isolate blocking operations from the interactive path. A full queue rejects with an actionable message instead of blocking the interface.

The shared task runtime (`src/task_runtime.py`) separates blocking work into bounded lanes. The configured worker capacities at this source snapshot are:

| Lane | Workers |
| --- | --- |
| Network | 4 |
| Network probe | 2 |
| Discovery protocol | 2 |
| Discovery detail | 4 |
| Disk | 2 |
| CPU | 2 |
| Media | 2 |
| Update | 1 |

These are worker limits, not measured throughput or an exhaustive inventory of every scheduler. The update lane is separate from ordinary network work; local worker refusal is not evidence that a receiver is unreachable.

#### Control plane and data plane

Cast and DLNA commands control the receiver. Media travels separately as direct HTTP, HLS or prepared MP4. Browser HTTP and Server-Sent Events carry control and progress. The mesh exchanges membership, library and read-only activity independently of receiver ownership. An observation, an accepted command and a transfer acknowledgement are never treated as playback.

#### Principal modules

`sc.py`, `setup/launch.py` and `src/cli.py` select the runtime. `sc_core_daemon.py`, `owner_arbitration.py` and `headless_state.py` provide the local owner and recovery boundary. `headless_portal.py`, `headless_portal_room.py`, `portal_commands.py`, `portal_uploads.py`, `portal_screens.py` and `portal_media.py` provide the browser room. `streamer.py`, `server.py` and `dlna.py` support media delivery; `mesh_*.py` and the in-process `sc_core.py` observer provide mesh services. Logical services are not necessarily separate OS processes; the future independently supervised room-authority design is not complete.

#### Traced invariants

Eleven safety invariants (INV-001 to INV-011) each name an owning module and a guarding pytest node, checked in both directions by `scripts/ci/check_invariants.py`. They cover receiver identity, one watchdog restart per generation, no hijack of foreign playback, validation before a destructive stop, unique HLS generations, stale-generation refusal, main-context callbacks, stale-callback fencing and refusal to touch the live desktop in tests.

Sources: README.md; docs/INVARIANTS.md; docs/ASYNC_WORKERS.md; docs/agents/architecture.md; src/async_jobs.py

### Media pipeline and capability selection

*A predictable path from source inspection to receiver-confirmed playback.*

#### Preflight

A bounded `ffmpeg -version` check runs off the interactive path before any existing receiver is stopped. FFprobe metadata is cached while file size and modification time match. On the first cast of an MKV, a 0.8-second sample is decoded with the selected audio track and subtitle filter, encoded privately and verified to contain real frames; this can add up to 20 seconds once per unchanged film. A failed preflight sends no cast command.

#### Direct play and conversion

Compatible files are passed through untouched. An explicit audio track, playback speed, rotation, aspect override, non-neutral picture setting, non-zero audio or subtitle delay, subtitle style or burn-in each require conversion. Conversion targets H.264 8-bit 4:2:0 with AAC over HLS.

#### Encoders

Linux uses VAAPI with a bounded software fallback; macOS and Windows use software libx264. Software output is bounded to 1080p and high-frame-rate sources to 30 fps. A VAAPI stall followed by a software success is remembered per FFmpeg binary, render device, driver and kernel: hardware is tried again after 10 minutes, then after an hour, then once a day if it keeps failing; a hardware start that works, or `smoothcast --reprobe-encoder`, clears it. A film the chip cannot read is converted in software until SmoothCast restarts, and does not count against the chip. FFmpeg runs at below-normal priority (`lower_ffmpeg_priority`).

#### Automatic quality

After first paint a short synthetic 1080p libx264 probe measures encode speed. Balanced quality is chosen only when that speed reaches 1.3× the source frame rate; otherwise Data saver caps software output at 1280×720. Positive measurements last 30 days and failed probes back off for two hours.

#### HLS serving

The server prefers port 8767 and falls back within 8767–8798. It listens only on loopback and the single LAN interface routed to the receiver, and answers 403 to every other client. Each cast has a random 128-bit generation token in its playlist and segment names; other tokens and earlier URLs return 404. Requests need a matching Host header, connections time out after 15 seconds of inactivity, and byte ranges follow RFC 7233.

#### Finite-media transfer runway

For an identified finite constant-rate source, the planner can estimate the initial buffer needed when measured source or target bandwidth is below the media consumption rate. With size S, consumption rate R and bottleneck B, the estimate is the ceiling of S × max(0, R − B) / R. Both legs must have valid warm measurements; missing evidence remains unknown. This is a route-planning estimate, not proof that bytes have arrived, variable-rate media will play continuously, or a receiver is ready.

#### DLNA and browser routes

DLNA uses SSDP discovery and UPnP SOAP AVTransport, and checks ConnectionManager formats where a renderer reports them. Compatible MP4 is direct, compatible MKV is remuxed, and anything else is transcoded before dispatch. Preparation needs roughly twice the source size and respects the scratch cap (`cache_cap_mb`, default 8192 MB, `0` for unlimited). Browser screens receive ranged original bytes or a progressive fragmented MP4.

> **Qualification.** `hw_port.py` ranks VAAPI, NVENC, QSV and VideoToolbox backends with unit-level evidence, but `streamer.py` still uses its fixed VAAPI path. The synthetic capability matrix (48 sources against six fake receiver profiles) tests decoder fit only. Neither establishes physical interoperability.

Sources: README.md; docs/PLAYBACK_MATRIX.md; docs/LOW_END.md; docs/PLATFORM_STATUS.md; src/server.py

### Audio, subtitles and picture processing

*Signal-processing choices and their effect on delivery and time.*

#### Audio chain

By default Dialogue uses the **Dialogue and spikes** compressor preset: threshold −28 dB, ratio 5:1, attack 5 ms, release 300 ms, 6 dB knee and 7 dB makeup, so adverts and action scenes stay near the level of speech. Night is one step firmer (−30 dB, 8:1, 3 ms, 350 ms). Both use a stereo-linked `acompressor` and `alimiter`, after your **Dialogue loudness boost** setting. In every named or Custom preset the louder channel sets the gain for both, so a gunshot or advert on one side is held down like one in the middle and the stereo image stays put. Custom starts from the default preset's values, and the **Original multiband** preset keeps the earlier three-band `mcompand`. Settings saved before 2.10 move from Original multiband to the new default once. There is no automatic input trim. Recognised 5.0, 5.1, 6.1, 7.1 and quad layouts use a centre-weighted stereo downmix (about +5 dB centre over FFmpeg's default matrix, lowered surrounds, no LFE). Original, stereo, mono and unrecognised layouts use the plain stereo downmix.

#### Metering

A fast FFmpeg pass splits the audio into raw input and post-chain output. The meter eases toward each target with attack 0.55 and release 0.16 ballistics at about 40 fps. The master meter reflects converted output only.

#### Loudness and delay

Optional EBU R128: programme −16 LUFS or album −18 LUFS with −1.5 dBFS true-peak limiting, off by default, for converted audio. Audio delay is ±5 s in 50 ms steps; subtitle delay is ±30 s in 100 ms steps. Both are stored per film and restart a running HLS or DLNA stream at the current position.

#### Source time

Seek offsets and 0.5×–2× speed are mapped back to source seconds, so the seek bar, saved position and diagnostics never show HLS segment time. Speed uses `-readrate` with rescaled presentation timestamps.

#### Subtitles

The command line can send external SRT, WebVTT and TTML as a receiver track; ASS and SSA always burn in, and casts made from the web room burn in every subtitle. SRT input is recognised as UTF-8, UTF-16 or Windows-1252 and staged as a private UTF-8 copy; files over 16 MiB are refused before playback. Embedded text and PGS, VobSub and DVB bitmap tracks are burned in, bitmap tracks on the software path. Style presets (`large`, `high-contrast`, `raised`) apply to plain-text subtitles only.

#### Picture

Brightness −0.5 to 0.5, contrast 0.5 to 1.5, saturation 0 to 2, hue −180° to 180°; neutral 0, 1, 1, 0. Filters are built as FFmpeg arguments, never shell text, and run before subtitles so caption colours are preserved. Automatic crop accepts a rectangle only when most `cropdetect` samples agree, it removes at least 2% and keeps at least 40% of the picture; automatic deinterlace applies `yadif` only when `idet` finds a consistent field order. Each detection pass is bounded to 12 seconds and cached per file.

#### HDR

HDR10 is recognised only when PQ transfer, BT.2020 primaries and a BT.2020 matrix are all signalled. It is converted with `zscale` and a Hable tone-map to BT.709 8-bit before subtitles. Missing filters fail before an owned session is replaced. HLG and Dolby Vision are separate work.

> **Qualification.** One recorded CPU sample (two-core Core m3, 1080p synthetic PQ source) ran the HDR chain at 0.135× real time. Appearance on reference footage, GPU paths and receiver display are not qualified.

Sources: README.md; docs/PICTURE_ADJUSTMENTS.md; docs/HDR_TONEMAP.md; docs/SUBTITLE_SCRUB_PREVIEW.md

### Discovery, sessions and recovery

*Separate evidence of reachability, ownership and confirmed playback.*

#### Discovery

Google Cast uses mDNS through the catt backend, with manual private IPv4 as a fallback. DLNA requires private IPv4 SSDP responses with a matching device-description host. Other SmoothCast hosts are advertised by a separate DNS-SD record carrying only a random instance ID, friendly name, protocol version and capability names. Network inspection is read-only.

#### Session fences

Receiver identity, session object and generation are captured before dispatch; late callbacks for a replaced session or device are discarded. Ambiguous or missing receiver identity never silently retargets the selection. A saved direct cast is re-attached only when the receiver still reports compatible playback. The daemon follows a queued YouTube video again only with a marker under 10 minutes old and a matching receiver, app, video and app session; it resumes a saved web-room file only within 30 minutes and after a fresh read shows the TV free.

#### Confirmation

A successful Cast command or DLNA SOAP call records `receiver_ack`. For play, pause and stop, `receiver_confirmed` is recorded only when a later status from the same receiver shows the expected state within 20 seconds; a first status read after that window is recorded as `unobserved`, not as a failure. Seeks and volume remain acknowledgement-only.

#### Recovery planner

`cast_recovery.py` is a pure planner that reads failure details and returns ordered options. Every recovery action goes through the normal cast path; there is no separate teardown route. The stream watchdog restarts an owned HLS encoder at most once per playback generation, and a direct-to-HLS fallback never stops playback SmoothCast does not own.

#### Receiver memory

Outcomes are keyed by SHA-256 digests of receiver identity and codec signature in an owner-only file: at most 200 receivers, 50 signatures each, 8 outcomes per signature, expiring after 90 days. `smoothcast --forget-receiver` removes one receiver. The hint never overrides a codec rejection or an explicit Direct-off setting.

#### Startup and teardown

A new primary verifies command-line signature and process start time before signalling its own leftover HLS server, encoder, audio-monitor or preview helper. DLNA scratch directories carry a process-held exclusive lease that FFmpeg inherits; crashed scratch is reclaimed only after ten minutes and only once its lease can be acquired. Nothing is terminated on a PID alone.

Sources: README.md; docs/CAST_RECOVERY.md; docs/RECEIVER_LEARNING.md; docs/COMMAND_TRACING.md; docs/INVARIANTS.md

### Room protocol and concurrency

*A LAN web server with an explicit authoritative model.*

#### Listener and session

The room binds to one private RFC 1918 address. An automatic port starts at TCP 666 and tries 667–675 on collision, then 8080–8089, then an OS-assigned port, and reports the real URL; an explicit high port is preserved. On Linux the versioned root-owned `lan-bind-v2` helper binds only TCP 80 and 666–675, and only after explicit administrator consent; without it the room keeps a numeric URL. `http://smoothcast.local/` works when the primary holds port 80 and redirects to the room's real port when needed. Failures are logged once per reason as `entry.port80.needs_setup`, `helper_failed`, `in_use` or `bind_failed`, and mDNS registration retries after 2 s, backing off to 30 s. `python3 scripts/check_lan_homepage.py` verifies the portless URL. `POST /api/login` returns an HTTP-only, same-site session cookie and a per-session CSRF token. Every mutation requires both, plus an allowed Host and Origin. Routes are also gated by a declared capability in `src/api_spec.py`; the same file generates the OpenAPI document served at `/api/openapi.json`.

#### Mutation semantics

Queue edits carry `queue_revision`; a stale edit is refused and the client refreshes. Commands carry the session ID and revision of the snapshot they were issued against, and a participant-scoped command ID: an identical retry replays its receipt, a reused ID with different content is rejected. Receipts live for 120 seconds in a cache of 512.

#### Receiver catalogue

The headless room scans Cast and DLNA independently of any open browser. The scan refreshes when 30 seconds old with one in flight; a failed protocol keeps its last known rows, and a wholly empty successful scan has a 90-second grace. The mesh consumes the same catalogue. The host's Receivers list in Settings polls only while its panel is on screen in a visible tab, never overlaps itself, and backs off to 60 s while the host is unreachable.

#### Reads and events

`GET /api/status` serves a versioned snapshot published by the daemon, with `snapshot_age_ms`. `/api/events` is a Server-Sent Events stream with `epoch:sequence` IDs; on reconnect the participant's own missed events are replayed and a full snapshot always follows. Polling remains as a fallback.

#### Limits

| Bound | Value |
| --- | --- |
| Session lifetime | 8 hours |
| Sessions / named participants | 128 / 32 |
| Roster inactivity | 45 seconds |
| House PIN | 6 digits; 5 attempts per 60 s, then a 60 s lockout |
| Read requests, per participant | burst 16, refill 4 per second |
| Mutations, per participant | burst 12, refill 6 per second |
| Upload requests, per participant | burst 40, refill 20 per second |
| Outstanding commands, per participant | 2 |
| Event streams | 64 in total, 4 per participant |
| Event replay cache | 128 frames of at most 64 KiB |
| HTTP connections | 64 |

Exceeding a rate budget returns 429 with `Retry-After`. Limits never apply to the host's own desktop controls.

#### Measured latency gates

Against a fake receiver, CI gates tap-to-acknowledged at p95 ≤ 100 ms and tap-to-receiver-confirmed at p95 ≤ 1 s with 1, 8 and 32 clients, and a change on one surface reaching the other within 500 ms p95 in both directions.

Sources: docs/LAN_PORTAL.md; docs/CLIENT_COHERENCE.md; docs/api/openapi.json; src/portal.py; src/portal_commands.py

### Uploads and transfer durability

*Transport acknowledgement, durable storage and playback are three different facts.*

#### Session contract

`POST /api/uploads` allocates an owner-bound private upload. Sequential `PUT /api/uploads/<id>` requests carry `Content-Range` and must start at the host's current `received` offset; gaps and overlaps are rejected. `DELETE` cancels and `POST …/complete` validates and finalises. The host's offset is always authoritative.

#### Chunks

The server advertises an 8 MiB maximum chunk and reads each request in 64 KiB blocks, so memory stays bounded. The browser starts at up to 1 MiB and adapts each chunk toward a 750 ms request, between 256 KiB and the server maximum. Upload PUTs have a 30-second socket read timeout.

#### Two offsets

`received` counts bytes written; `committed` counts bytes made durable. An `fsync` checkpoint runs once 16 MiB are unsynced or 5 seconds have passed, and finalisation syncs the remainder. A short or disconnected chunk is truncated to its starting offset; a failed checkpoint rolls every offset back together.

#### Resume and identity

The browser stores only session metadata, never media bytes. On resume it compares name, size, modification time and a fingerprint sampled from the first, middle and last 64 KiB. This detects accidental substitution; it is not whole-file cryptographic verification.

#### Cast while receiving

A growing upload may start casting when its container is progressively readable (MKV, MPEG-TS, WebM, MPEG, or MP4/MOV whose index precedes the media data). `early_cast_policy.py` starts once the remaining transfer, with a 1.5× safety margin, fits inside the estimated playback duration. The default floor is 16 MiB (clamped for small media); after 64 MiB the margin relaxes, but an unsustainable or unknown upload rate still waits. FFmpeg reads through a private loopback Range server that waits on the upload watermark, and the cast is always converted to HLS, so a receiver is never handed a partial file.

#### Limits

Three active uploads, a 512 MiB free-space reserve, staging in a mode-0700 directory with mode-0600 partial files. Audio uploads are limited to 512 MiB and 24 hours and must probe as a readable audio-only stream. Partials older than seven days are removed. A finished file that a guest uploaded is deleted overnight, after 04:00 on this computer, unless it is still in Up Next or playing. Files uploaded by the host, and guest files from versions that did not record who uploaded them, are not part of this; they go after 14 days without use, unless queued or playing.

> **Qualification.** Queue-only uploads persist a private sidecar at each durable checkpoint, but re-binding a browser to its upload after a full host restart is not yet wired (#568). A RAM-backed benchmark is recorded; disk-backed and real Wi-Fi throughput are unmeasured. The next-generation mesh transfer contract (`transfer_session.py`) is defined but not yet the live API (#569).

Sources: docs/UPLOAD_ARCHITECTURE.md; docs/WEB_TRANSFER_JOURNEY.md; docs/TRANSFER_ARCHITECTURE.md; src/portal_uploads.py; src/early_cast_policy.py

### Browser screens and web parity

*Independent playback contexts without mirroring the host desktop.*

#### Registration and isolation

A joined browser opens `/screen` and registers a named target. Only the registering session may poll or report for it; any participant may command it. Commands are sequenced per screen and replay their receipt on retry; a late report about an earlier item cannot overwrite a newer one. Signing a guest out removes their screens and blocks further media reads at once.

#### Serving

Media is addressed only by opaque queue IDs, and only items currently in the queue can be streamed. Symlinks, directories and vanished files are refused at open time. The browser reports which containers it can decode: decodable files are served as ranged original bytes, others as a host-converted fragmented MP4 at below-normal priority. A conversion dies with its connection, and a seek restarts it at the new position.

| Bound | Value |
| --- | --- |
| Screens per room | 8 |
| Concurrent media streams | 8 (shared with mesh file streams) |
| Concurrent conversions | 2 |
| Shown as not responding | after 12 seconds without contact |
| Removed | after 30 seconds |

#### Browser capability and historical parity

`docs/WEB_DESKTOP_PARITY.md` preserves the earlier parity inventory. Current operating behaviour is governed by the headless web interface and its capability/authority checks. The former GTK inventory is not a promise that its old menu or native window still exists.

| Area | Browser state |
| --- | --- |
| Transport, seek and timing | Present |
| Queue, Find and link acquisition | Present |
| Chapters | Present |
| Target selection, room activity and mesh health | Present |
| Host settings and display name | Present (host session writes; guests read, and may also change the Audio settings) |
| Soundtrack, lip-sync and volume | Partial (#635) |
| Subtitle track, toggle and timing | Partial (#635) |
| Colour adjustments | Capability-dependent; see current controls (#635) |
| Audio processing | Capability-dependent; see current controls (#635) |
| Local preview | Browser local playback, separate from receiver control |

Sources: docs/LAN_PORTAL.md; docs/WEB_DESKTOP_PARITY.md; src/portal_screens.py; src/portal_media.py

### Mesh membership and replication

*Leaderless inventory, single-writer records and explicit reachability.*

#### Implemented layers

Wire model and bounds, UDP presence beacon, SWIM-style membership, RPC router, delta-state replication, target visibility, persistent cache, web-client presence, abuse resistance and the network UI are implemented. The in-process `sc_core` observer publishes a bounded house snapshot. The mesh is on by default on a private LAN and binds only to private, link-local and loopback addresses. `mesh_enabled`, `mesh_seeds` and `mesh_strict` configure it; disabling it opens no sockets and starts no threads.

#### Identity and records

A node has a persisted 128-bit `node_id`, a per-start `boot_id`, an `incarnation` counter and a record revision. Each node is the sole writer of its own record; peers replicate it. Endpoints are attributes, not identity. Identity is pinned on first sight so a duplicate or replaced node is detected and kept out of the merge.

#### Presence and failure detection

A join burst at 0, 100, 300, 700 and 1500 ms, then one jittered beacon per second. A node becomes suspect after three missed beats and a failed probe, and dead about three seconds later unless it refutes. Witness probes through other nodes avoid one bad link causing a false alarm. Direct evidence can revive a timed-out node; second-hand claims cannot. Dead boots are remembered for 60 seconds.

| Bound | Value |
| --- | --- |
| Datagram | 512 bytes |
| Node record / whole mesh state | 16 KiB / 512 KiB |
| RPC body / sync reply | 128 KiB / chunked under 100 KiB |
| Nodes, targets and clients per record | 64 each |
| Cache retention | peers 7 days, targets 30 days |

Design budgets asserted in the simulator: join visible everywhere in ≤ 1 s typical and ≤ 3 s p99, clean leave removed in ≤ 500 ms, silent loss detected in about 6–7 s, steady traffic ≤ 2 KB/s per node at 20 nodes.

#### Advisory primary and room authority

The legacy advisory primary is an entry and display hint computed from announced start order. It owns no other node's room, queue, receiver or media. The 3.0.0 `mesh.room.authority.v1` capability defines a bounded command object (8192 encoded bytes, depth 6), term and configuration epochs, and receipt phases from `pending` through `confirmed`, `failed` and `uncertain`.

> **Qualification.** Only the pure wire-validation contract for room authority exists. No production authority switch, election, durable journal or transport registration is claimed (#1227–#1233). Trusted-LAN identity is recognition, not cryptographic authentication, and presence and sync are plaintext.

Sources: docs/MESH_DESIGN.md; docs/MESH_AUTHORITY.md; docs/MESH_SECURITY.md; src/mesh_model.py

### Library index and file delivery

*Local content identity with explicit shared-folder boundaries.*

#### Private index

`smoothcast --library-index scan <folder>` builds a private SQLite index of chosen folders: path, size, modification time, device and inode, a full SHA-256 hashed in 1 MiB blocks, and optional FFprobe metadata. Unchanged files reuse their digest. Defaults are 10,000 files, 10,000 directories and 16 levels; reaching a limit exits non-zero and keeps existing rows. Symlinks and junctions are never traversed. `--probe` runs local-only FFprobe with network protocols disabled and a 12-second timeout. `list` returns at most 1,000 rows per request.

#### Replicated catalogue (`search.v1`)

| Route | Purpose |
| --- | --- |
| `GET /mesh/library/generation` | `{origin, epoch, seq, count, caps}`: a cheap change detector |
| `GET /mesh/library/changes` | Ordered upserts and deletes after a sequence; 410 when the epoch changed |
| `GET /mesh/library/snapshot` | Paginated shared entries, continued with `changes` |
| `GET /mesh/library/search` | Live query against this node's shared library |

Pages hold at most 5,000 entries, one snapshot stream is served per client, and beyond about ten requests a second a node answers 429. Only shared folders are served, with a folder label and relative path. Absolute paths, inode numbers and modification times never leave the node. Appliers validate every entry and discard a malformed page.

#### Range streaming

`GET` or `HEAD /mesh/file/<content_key>` returns ranged bytes. A node serves the file itself when it is in a shared folder; otherwise it proxies to an online peer whose replica lists the key, forwarding the range and resuming at the exact byte offset for up to three retries. `X-SmoothCast-Hop: 1` prevents a second proxy hop. Streams share the eight-stream pool and return 503 beyond it.

Sources: docs/LIBRARY_INDEX.md; docs/MESH_PROTOCOL.md; docs/MESH_SEARCH.md; src/library_replication.py; src/mesh_files.py

### External acquisition and egress

*Authorised sources, constrained workers and no trust in an unproven sandbox.*

#### Job contract

A guest confirms acquisition authority with each request. The room host executes: one active worker and at most four outstanding jobs per room, with the same canonical source coalesced. Stages are pending, resolving, downloading, verifying, queueing and ready, or a failure or cancellation. Free disk space is the only size limit: a download starts when the file fits with 3 GiB to spare and stops if free space falls below 1.5 GiB. A refused download says how much free space it needs. It may take 30 minutes, or longer for files over 2 GiB, up to 12 hours. The feed never publishes a source URL, tracker, infohash, host path or peer address.

#### Sources

HTTPS single-video YouTube links (no playlists or live streams) and v1 public magnet infohashes. Guest tracker and webseed parameters are discarded. Torrent metadata is matched to the requested infohash and checked for unsafe paths and size; the largest supported media file is selected, and no seeding is requested. The host's Settings pane lists the installed addons, caps results at 1–50, and sets DHT and up to 100 of your own announce trackers (no credentials or query parameters) for new acquisitions on that node. When an addon names a file inside a pack, that file is taken if it is supported media; otherwise the largest is. Discovery and acquisition have separate readiness gates: a qualified HTTPS worker can search without a peer-capable download worker. Canonical magnet copy does not contact a tracker. YouTube search is metadata-only: 1–200 character query, ten results a page (**More YouTube results** reaches at most 600 ranked entries), one process, and a deadline and output budget that start at 20 seconds and 512 KiB and grow with depth. UDP trackers need an explicit port and cannot be measured from the host; live peer-capable isolation qualification remains outstanding.

#### Sandbox

Providers are off until the owner enables them (`portal_link_youtube`, `portal_link_magnet`) and a launcher has a passing saved verdict. `smoothcast --link-check --tools-only --qualify` runs a probe through the launcher and checks host-side that it could not reach IPv4 or IPv6 loopback, the private LAN, the cloud metadata address or a canary in the home directory, and that no child outlived it. The verdict is bound to the launcher's and each engine's path, size, modification time and SHA-256.

#### Reference launcher

`smoothcast --link-check --setup` installs a bubblewrap wrapper on Linux: empty home and `/tmp`, private PID and IPC namespaces, write access to staging only, and no network except HTTP(S) through a filtering proxy that resolves names itself, requires every answer to be public unicast, re-checks every connection, and allows `CONNECT` to ports 80 and 443 with at most 16 tunnels. It refuses `aria2c`, because BitTorrent peers cannot be proxied.

#### Mesh workers

Cross-node acquisition telemetry (`mesh.acquisition.telemetry.v1`) is read-only and carries no titles, URLs or infohashes. Assignment (`mesh.acquisition.assign.v1`) is opt-in on both sides (`mesh_remote_acquisition`, `mesh_accept_acquisition`, both off by default): jobs are generation-fenced, an expired lease marks a job ambiguous rather than reassigning it, and the host collects a finished file through a 15-minute single-file ticket, publishing it only when byte count and SHA-256 match.

Backing up to another computer (`mesh_backups`, off by default, Settings > Shared room) copies files you upload or torrent from the host computer's own browser to one other computer in the mesh, checked by full SHA-256. Guests' uploads are never copied. Any non-revoked mesh computer running the room may hold copies, even with its own switch off, in a separate `mesh-backups` data folder of at most 20 GB, and it keeps 2 GiB of disk free. Removing a room upload also removes its backup. Torrent downloads have no room removal yet, so their backups stay until deleted by hand. There is no automatic restore or playback failover yet.

> **Qualification.** Real YouTube downloads were not run for the reference launcher, and live provider qualification on native installs is open (#588). A host with no local worker cannot yet submit jobs remotely (#589).

Sources: docs/LINK_SANDBOX.md; docs/LAN_PORTAL.md; docs/MESH_PROTOCOL.md; docs/MAGNET_DISCOVERY.md; src/link_acquisition.py; src/magnet_sources.py; src/portal.py

### Security model

*Trust is explicit. Limits and evidence matter more than reassuring labels.*

#### Trust boundary

SmoothCast trusts the home LAN and nothing beyond it. Listeners bind to private, link-local and loopback addresses only, public sources are refused, and no router mapping is ever requested. Out of scope by design: hostile residents, shared office or student networks, and internet exposure.

| Attacker | Defence |
| --- | --- |
| Hostile web page in a guest's browser | Session cookie, per-session CSRF token and Host/Origin validation; DNS rebinding fails the Host check on the room, HLS and DLNA listeners |
| Buggy or flooding device on the LAN | Bounded parsers, per-participant and per-source token buckets, capped tables, connection and stream limits |
| Cloned or confused node | Pinned identity; the later-started process gives up the ID |
| Stale or replayed request | Revisions, command IDs, generations and nonces that only move forward |
| Accidental file exposure | Opaque IDs, shared-root containment, symlink refusal at open time |

#### Media listeners

The HLS server and the DLNA media listener each bind only to the interface routed to the selected receiver, restrict clients to that receiver and loopback, and use unguessable per-session tokens. Internal session files, logs, staged subtitles and directory listings are not served.

#### Control API

Off by default. `smoothcast --control-api serve` listens on loopback (port 8800) or a named private address, never `0.0.0.0`. Every request needs a bearer token of at least 16 characters, compared in constant time. No CORS headers are sent. Casting is refused unless `--media-root` is given, and then only for files inside it after resolving symlinks.

#### Local data

Settings, queues, history and receiver memory live outside the program directory with owner-only permissions. Logs are bounded (10,000 lines, 2 MiB retained). The diagnostics bundle masks LAN addresses, reduces paths to base names, redacts credential-like keys and is capped at 256 KiB. It also lists the last 32 control commands handled by the running app (kept in memory only, at most 96 commands of 24 steps each): where each came from (portal, desktop, CLI or control API), the action, start time, timed steps and outcome (completed, confirmed, unconfirmed, unobserved, rejected, failed or pending). Guest identities, receiver names, addresses, media titles, paths, tokens, payloads and error text are never recorded. The list is empty in a bundle written by a separate `smoothcast diagnose` process, which has handled no commands.

#### Accepted residual risks

The room, presence and sync are plaintext on the LAN. On an open room anyone on that network can control playback. Mesh identity can be claimed by a device on an open LAN while the real node is silent. A hostile LAN member can still consume a node's bounded CPU.

Sources: docs/VISION.md; docs/PORTAL_THREAT_MODEL.md; docs/MESH_SECURITY.md; SECURITY.md; README.md

### Responsiveness and observability

*Bound the work, measure real outcomes and keep the interface moving.*

#### Budgets

| Property | Bound | Evidence |
| --- | --- | --- |
| Web tap to acknowledged | p95 ≤ 100 ms at 1, 8 and 32 clients | CI gate, fake receiver |
| Web tap to receiver-confirmed | p95 ≤ 1 s | CI gate, fake receiver |
| Desktop ⇄ web freshness | p95 ≤ 500 ms each way | CI gate |
| Window interactive | under 800 ms on reference hardware | Target; import gate in CI |
| Startup imports | at most 460 modules, under 3 s | CI gate |
| Idle, hidden window | at most one timer wake-up per second | Scheduler test |
| Native interaction, 1,000-item queue | p95 ≤ 16 ms for transport | Evaluator guarded; live run not yet a CI job (#627) |

#### Idle discipline

Playhead and meter callbacks (500 ms and 100 ms) exist only while playback is active and the window is mapped. Receiver status is checked every 4 seconds while playing or focused and every 30 seconds when idle. Portal, discovery, MPRIS and update checks start at low priority after first paint.

#### Command tracing

A memory-only ring holds 96 command traces of up to 24 stages; the latest 32 appear in an exported bundle. Traces carry opaque IDs and never receiver names, addresses, titles, paths or payloads.

#### Reliability summaries

Opt-in local summaries keep at most 100 records from 30 days: outcome, time from cast to first observed receiver `PLAYING`, playing and buffering time, and rebuffer count. Unknown values stay null. Time to `PLAYING` is a status-poll measurement, not a first-frame measurement.

#### Jank and startup

A watchdog records main-loop stalls over 100 ms with bounded, scrubbed stack samples. The startup timeline records activate, window built, presented, first frame and interactive, and is included in diagnostics.

> **Qualification.** Budgets against a fake receiver measure protocol and status latency, not a physical television. Out-of-band changes reaching every client within a second (#445), capability-driven remote controls (#337) and buffering shown on every remote (#338) have no automated gate yet. Developer telemetry is a separate, explicitly enrolled tool; the application never contacts GitHub for it.

Sources: docs/RELIABILITY.md; docs/CLIENT_COHERENCE.md; docs/COMMAND_TRACING.md; docs/TELEMETRY.md

### Automation and integration

*Scriptable without a window, a display or a desktop session.*

#### Command line

`smoothcast cast Film.mkv -d "Living Room"` casts directly if compatible and converts otherwise; `--offset`, `--subs`, `--no-subs`, `--mode auto|direct|transcode`, `--quality`, `--audio` and `--title` refine it. `pause`, `resume`, `stop`, `seek` and `status` take the same `-d` name or IPv4, or `SMOOTHCAST_DEVICE`. `--json` prints exactly one object.

| Exit code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | The operation failed |
| 2 | Usage error |
| 3 | Receiver unreachable or offline |
| 4 | Media missing, unreadable or unsupported |

#### Local control API

| Endpoint | Result |
| --- | --- |
| `GET /v1/health` | Liveness and version |
| `GET /v1/status?device=` | State, position, duration, title, volume |
| `POST /v1/pause`, `/v1/resume`, `/v1/stop` | Transport |
| `POST /v1/seek` | New position |
| `POST /v1/cast` | Start a cast from an allowed media root |

Request bodies are limited to 64 KiB and one receiver command runs at a time. Intended for Home Assistant and scripts on loopback or a trusted LAN.

#### Desktop integration

MPRIS2 (`org.mpris.MediaPlayer2.smoothcast`) exposes play/pause, next, previous, seek, metadata and position on Linux. When SmoothCast does not own playback it reports `Stopped` and exposes no controls. A second launch starts or attaches to the existing local owner and forwards applicable media arguments; the web room replaces the former native window.

#### Maintenance commands

`--version` and `--build-id`; `--diagnostics [path]`; `--network-check` for an intentionally selected private receiver; `--link-check`; `--library-index`; `--forget-receiver`; `--reprobe-encoder`; `--demo`.

> **Qualification.** The command line and control API control Google Cast receivers only; DLNA is not supported there yet. Both are covered by portable tests with fake handlers; a real-receiver check is pending.

Sources: README.md; src/control_api.py; src/cli.py; src/mpris.py

### Installation, identity and updates

*The version on screen must describe the code that is actually running.*

#### Entry point

`sc.py` prepares the isolated runtime, selects the registered installation and activates one primary instance. Platform scripts under `setup/` handle native dependencies. Version lookup is side-effect free. Per-user state lives outside the program tree, including an `install-state.sqlite3` holding an install UUID and at most 2,000 local activity rows. Same-root repairs and managed generations use the stable installation identity. An independently enrolled developer exporter can publish allowlisted aggregates to a private engineering repository; it does not export raw local activity records.

#### Build identity

`src/version.py` is the single SemVer authority. Every integrated change advances PATCH. Each build with available provenance shows `vX.Y.Z - YYYY-MM-DD HHMMSS - Codename` in the web room, screen and nodes headers: the commit time in UTC and a two-word mnemonic. Identity is frozen at import; the full SHA from `smoothcast --build-id` is authoritative.

#### Running, installed, available

These are different facts and are never merged. Loaded modules are not hot-reloaded. If the on-disk release changes while the app is open, an installed-versus-running notice appears. A staged update is shown as **Next** beside the running identity, never in place of it.

#### Installed copies update from the web only

An installed copy resolves, downloads and qualifies its candidate from the official remote (`github.com/gmanldn/smoothcast`, `develop`), preferring a pinned HTTPS archive of the exact commit. It never reads a development checkout. If the installed updater is missing, a symlink or fails, the running build is kept. Automatic installation is Linux-only today; the tip is chosen independently of hosted CI. A background check runs on a nominal 30-second cadence with coalesced polls and error backoff, and an orange control in the web room's top right states the result: checking, downloading, verified ready, applying, restart needed, current or an actionable failure. Orange means a verified candidate you can act on, not merely a newer upstream version.

#### Updates and casting

Updates that restart SmoothCast install themselves together, as the newest version, at most once every 30 minutes. The update button on the SmoothCast computer shows that one is waiting; press **Restart now** to install it at once.

An update must never interrupt a cast, a transfer or the page you are on. Process roles are tagged so a bounce touches only SmoothCast's own affected services; transfer admission is fenced so an idle restart cannot cut a transfer off; and a protected handoff requires a casting-owner readiness receipt. Cooperative prepare, ready and reattach messages are specified (#3985) and idle-only casting admission is enforced. A change whose scope cannot be proven non-disruptive stays staged behind the manual **Update** button. A separate cast agent that survives daemon restarts is designed but awaits approval (#3989).

#### Update checks and trust

Ordinary source installation and launch follow the official develop tip, with integrity and forward-ancestry checks. The installed updater does not consume a local checkout or the test branch. Background activation retains owner consent, exact identity, local health, playback and transfer admission, and rollback protections. Invalid signatures are refused; unsigned source is not a signed-release guarantee. Historical optional release-notification controls do not define the managed installer policy.

#### Managed generations

The updater stages an exact commit through an archive gate that rejects traversal, links, case collisions and compression bombs, into an immutable `releases/<sha>` with a SHA-256 manifest. Activation re-hashes the tree, runs a GUI-free health probe and replaces a single owner-only `active.json` atomically under an expiring lease. The new primary must acknowledge its exact commit, otherwise the previous generation is restored. Hosted qualification is separate: it controls promotion to test, not the installed develop updater. Local integrity, ancestry, activation health, consent and rollback gates remain mandatory.

#### Installed Linux nodes

With explicit consent (`auto_update_installed`), a systemd user timer checks regularly and stages builds in the background. It switches only when there is one primary, no recent upload or transfer, and either no playback or a qualified direct or HLS cast whose workers outlive the window. `bounce.py` does the same for a source checkout on request and refuses a dirty or diverged tree.

> **Qualification.** Managed activation and rollback primitives exist. The recorded host report #3756 observed two automatic activations in the 2.6 series, not uninterrupted playback across all update types or platforms. Unknown activity refuses restart, and staging uses a dedicated update worker. Zero-interruption handoff, native cross-platform update lifecycle and full exact-head qualification remain unverified; no universal zero-downtime updater is claimed.

Sources: docs/UPDATE_ARCHITECTURE.md; docs/BOUNCE.md; docs/RELEASE_FLOW.md; docs/INSTALL_STATE.md

### Packaging and platform evidence

*What has been built, what has been run and where.*

#### Packaging

PyInstaller is the canonical packager and builds on the target operating system: a `dist/SmoothCast/` folder with `SmoothCast` and a headless `SmoothCastCLI`, plus `SmoothCast.app` on macOS. FFmpeg is not redistributed in the bundle. A Python wheel is validated for install contracts but is not a desktop release.

| Artefact | Evidence |
| --- | --- |
| Windows MSI (WiX v6) | Unsigned. Run 46215614937, 29 November 2026, at v2.3.567 on a hosted Windows 2025 runner: install, repair, uninstall, A-to-B upgrade, downgrade rejection and settings preservation passed |
| macOS disk image | Unsigned, not notarised; built on `macos-15` with a headless package check |
| Flatpak | Experimental fail-closed recipe with an offline structural test; not an installable release (#263) |
| Linux source install | The working reference path |
| Debian 13 amd64 .deb | Native-payload assembly helper present (`scripts/ci/build_debian_deb.py`); full native package lifecycle, package-owned update boundary and qualified distribution not yet established |

#### Platform matrix

| Platform | Automated evidence | Native GUI and real cast |
| --- | --- | --- |
| Linux (Debian 13 workbench, Ubuntu 24.04 CI) | Portable regression, media integration, setup contract, installed artefact | Unverified in the recorded matrix |
| macOS 15 runner | Portable regression, setup contract, installed artefact | Unverified |
| Windows 2025 runner | Portable regression, setup contract, installed artefact | Unverified |

The matrix is a historical capability/evidence map, not an exact-head verdict. The last qualified release tag at this review is v2.8.0; consult the live qualification runs and platform evidence for the exact version and environment. Passing package or protocol tests does not qualify physical playback.

#### Devices

`docs/DEVICE_COMPATIBILITY.md` lists receivers only from dated, human-observed reports recorded with `scripts/qualify_device.py`. It currently holds no verified receiver rows. `scripts/generate_test_media.py` produces an offline fixture pack for a qualification session.

> **Qualification.** Signing and notarisation (#536, #538), approved bundled FFmpeg for Windows (#529), a pristine offline Windows VM, forced MSI rollback and physical-device runs (#208, #209, #537) remain separate release gates.

Sources: docs/PACKAGING.md; docs/PLATFORM_STATUS.md; docs/DEVICE_COMPATIBILITY.md; docs/DEVICE_QUALIFICATION.md; docs/FLATPAK.md

### Testing and qualification

*A rigorous record of what has and has not been demonstrated.*

#### Headless by rule

Routine tests never launch the real window, steal desktop focus or contact a real receiver. Pytest marks its subprocesses with a GUI-refusal flag, and the normal launcher refuses `--self-test` before bootstrap. The current browser suite runs in isolated Chromium with loopback fake receivers; retired GTK widget tooling is historical.

#### Layers

| Layer | What it uses |
| --- | --- |
| Portable suite | Fake receivers, synthetic media, loopback HTTP, fake clocks |
| Google Cast protocol fake | An in-process CASTV2 receiver (`fakecast`) |
| Mesh simulator | Deterministic network and clock, with budget assertions |
| Real-FFmpeg lane | Synthetic clips through actual filters and encoders |
| Browser smoke (opt-in) | Headless Chromium against the served room page |
| Performance lane (opt-in) | Control latency and cross-surface freshness against checked-in baselines |

Patch-level changes take a fast lane; CI qualifies `develop` lazily and fast-forwards a `test` branch to the newest commit that passed every lane. Live updates track the official `develop` tip behind local integrity, ancestry, health and rollback gates, not `test`. The full regression suite is required for MINOR and MAJOR releases, and a rebuilt manual PDF is too.

#### Granite 1 — protect the contract

Define good. Prove the failure. Implement good. Try to break good. Protect it forever. Contract-first tests specify independent observable outcomes before code changes; focused deterministic checks run first, then realistic fault injection, property tests and relevant smoke journeys. Preserve established assertions and exercise actual protocol, decoded media, durable bytes, real browser actions and recovery boundaries where applicable. A passing internal flag is not necessarily a passing product journey.

The curated `scripts/ci/reliability_mutations.py` catalogue covers stale queue and mesh authority, metadata and artwork, finite-media runway, exact idle admission, redundant work and screen geometry. The reviewed source contains 14 deliberate mutations. Run the full catalogue or an exact named subset using `--only`; a valid identical-case green baseline and attributable assertion failure are required. Survivors are coverage gaps, while collection errors, timeouts and missing evidence are invalid rather than kills. This catalogue count is not a claim that all mutations have been killed on this SHA.

#### Ratchets

Registered invariants, coverage floors, state/action contracts, error catalogue, UX-copy checks and OpenAPI checks guard against drift. They are tripwires, not a proof of correctness or of the accuracy of every paragraph in this manual. Never weaken a valid test to disguise a regression. Improve efficiency through small fixtures, appropriate risk-based selection, reuse of valid evidence and measured CPU and token cost, not by skipping necessary checks.

#### Release qualification

`scripts/ci/release_qualification.py` reports a release as not qualified until dated evidence is recorded per check. For the current strict qualification programme, Linux, macOS and Windows regressions, portable Python 3.10/3.13, setup and installed-wheel checks, native artifacts, FFmpeg/media integration, real-browser journeys and simulated receivers are covered by the applicable release gates. The former exact-2.7.0 macOS exception is not a general waiver. Physical receiver playback checks are tracked separately in `#208`. A missing entry means pending, never passing.

Sources: docs/GRANITE_1.md; docs/TESTING.md; docs/agents/testing.md; docs/RELEASE_QUALIFICATION.md; docs/CLIENT_COHERENCE.md; scripts/ci/reliability_mutations.py

### Reference map

*This guide is a map. The pinned repository is the authority.*

| Topic | Read |
| --- | --- |
| Product promise and direction | README.md, docs/PRODUCT.md, docs/VISION.md |
| Shared room, screens and acquisition | docs/LAN_PORTAL.md |
| Uploads and transfers | docs/WEB_TRANSFER_JOURNEY.md, docs/UPLOAD_ARCHITECTURE.md, docs/TRANSFER_ARCHITECTURE.md |
| Web and desktop coherence | docs/WEB_DESKTOP_PARITY.md, docs/CLIENT_COHERENCE.md |
| Mesh | docs/MESH_DESIGN.md, docs/MESH_PROTOCOL.md, docs/MESH_SEARCH.md, docs/MESH_AUTHORITY.md, docs/MESH_SECURITY.md |
| Security | SECURITY.md, docs/PORTAL_THREAT_MODEL.md, docs/LINK_SANDBOX.md |
| Media | docs/PICTURE_ADJUSTMENTS.md, docs/HDR_TONEMAP.md, docs/LOW_END.md, docs/CHAPTER_NAVIGATION.md |
| Reliability and errors | docs/INVARIANTS.md, docs/RELIABILITY.md, docs/ERRORS.md, docs/CAST_RECOVERY.md |
| Engineering philosophy, testing and mutation | docs/GRANITE_1.md, docs/TEST_IMPACT.md, docs/TESTING.md |
| Updates and packaging | docs/UPDATE_ARCHITECTURE.md, docs/CAST_AGENT.md, docs/BOUNCE.md, docs/PACKAGING.md, docs/PLATFORM_STATUS.md |
| Exact API contract | docs/api/openapi.json, served at `/api/openapi.json` |

#### Snapshot

This 9 December 2026 text revision describes the reviewed `develop` snapshot c6112848ed8f, which contains the `v2.8.0` tag. 2.8.0 is released; the 2.9.0 programme is development, not release status. The committed PDF and earlier loopback screenshots have not been regenerated for this revision. Source and live evidence remain authoritative.

#### Licence

SmoothCast is free software under the GNU General Public License, version 3 or later, distributed without warranty. Copyright © 2026 gmanldn. Support is optional and buys no features or priority.

Sources: github.com/gmanldn/smoothcast; CHANGELOG.md; docs/ISSUES.md; LICENSE; docs/FUNDING.md
