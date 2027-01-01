# SmoothCast

**Media, Automatically**

A headless media service for Chromecast, DLNA and browser screens, with one responsive web UI. The canonical launcher `sc.py` starts or attaches to the windowless daemon and opens the browser; GTK is not a runtime prerequisite, and there is no native-window fallback (#2007). Linux MPRIS uses dbus-fast. Tray, desktop notifications, global shortcuts and native drag/drop were retired. See [architecture](docs/MESH2_LIFECYCLE.md), [manual](docs/SmoothCast_Manual.md) and [release flow](docs/RELEASE_FLOW.md).

**Release status:** `v2.8.0` is the latest tagged release; `develop` carries later 2.8.x builds that are not release-qualified. The installed updater follows official `develop`, not `test`. [Release flow](docs/RELEASE_FLOW.md) and [platform evidence](docs/PLATFORM_STATUS.md). [Outcome scoreboard](docs/SCOREBOARD.md).

## Why SmoothCast

**The tool that plays your media on every screen in the house, and lets everyone in the room join in.**

- **Everyone's hands on the queue, nobody installs anything.** Guests scan a QR code, join with their name and add songs and films from their own phone, vote, reorder and control playback. No app, no account, no cloud.
- **Every device is a screen.** Open the room's `/screen` page on a TV, tablet, laptop or spare phone and it becomes a display or speaker for the shared queue. Chromecast, DLNA TVs and browsers all appear as targets; formats a browser cannot play are converted on the host automatically.
- **Host or client, your choice.** A computer with the media runs SmoothCast as the host; every other device only needs a browser. Several hosts can coexist on one network.
- **Bullet-proof by design.** Fenced, idempotent commands; stale or double taps cannot skip a film; a failing guest, screen or receiver never interrupts what is playing; recoveries are automatic and every failure is explained in plain words.
- **Built for the home network.** Everything stays on your LAN and is never reachable from the internet. Anyone you've given the Wi-Fi password is trusted to join; joining is open by default, with an optional House PIN for untrusted Wi-Fi. Sessions expire and the host can sign everyone out at any time.

See [what makes SmoothCast different](docs/PRODUCT.md) for the roles and guarantees, and the [vision](docs/VISION.md) for where it is going: one smart mesh of media nodes, web clients and casting targets, controlled as one, with a shared queue.

## Features

- **Screens: any browser is a display or speaker** — a paired phone, tablet, laptop or smart-TV browser opens `/screen` and plays the shared queue on itself, with direct play when the browser supports the format and a bounded, nice'd FFmpeg conversion when it does not; the host can disable guest screens (see [Screens](docs/LAN_PORTAL.md#screens-browsers-as-playback-targets))

- **Audio meters** — the web audio panel shows analysed input and output levels, net chain gain and compressor gain reduction
- **Dialogue auto-fix** — multiband compressor (mcompand) and limiter chain that keeps dialogue audible over action scenes; no automatic loudness boost, so set the manual gain for quiet films
- **Night mode** — stronger compression for late-night low-volume viewing
- **Dialogue-first surround downmix** — with the Dialogue or Night profile, 5.0/5.1/6.1/7.1 and quad tracks are mixed to stereo with the centre channel lifted ~5 dB over FFmpeg's default matrix, surrounds lowered, the LFE dropped and no clipping. Original, stereo/mono and unrecognised layouts keep the plain `-ac 2` downmix
- **Live position tracking** — seek bar stays on the original film timeline through pause/resume, seeks and 0.5×–2× playback; HLS time is converted to source time
- **Shared room with optional House PIN** — everyone on the local network can join with their name, see who is present, add videos to the shared queue, vote, reorder/remove/play titles, and control play/pause, skip, seek and volume from a phone (guests can set the TV volume to at most 60%; if it is already louder they can only turn it down; the host has no limit)
- **Web console** — one responsive page with Now Playing, transport, queue, Find, subtitle and picture controls and diagnostics, on phones and desktops
- **Audio-only queue and casting** — MP3, AAC/M4A, FLAC, Ogg/Opus, WAV and AIFF files are probed and queued with duration and codec details; Google Cast uses an AAC-only HLS transcode path with no placeholder video
- **HLS transcoding** — Linux VAAPI H.264 encoding with a bounded software fallback for video; macOS/Windows start with software libx264; audio-only sources skip video planning and encoding; selects the LAN source IP routed to the Chromecast
- **Direct play** — untouched passthrough for compatible files; playback speed/rotation automatically switch to the transcode path
- **Remote media and acquisition** — direct HTTP(S) media and explicitly supported YouTube/magnet workflows use separate validated routes; external acquisition requires applicable policy and worker qualification. See [LAN portal](docs/LAN_PORTAL.md#youtube-and-bittorrent-link-acquisition-587). Only acquire media you are entitled to.
- **YouTube in Find and on the TV** — **More YouTube results** goes up to 600 ranked entries (YouTube usually runs out first). After a video loads, SmoothCast asks the TV's YouTube app to switch autoplay off; it never switches it back on, so it may stay off.
- **Live transcript for YouTube casts** — the host presses **Start transcript** under Smart Subtitles and YouTube's own caption text appears on the web page. The fetch is unofficial and may stop working; it needs link isolation, yt-dlp and the external video lookup setting.
- **Magnet results from addons** — Find gets magnet results from the Stremio-protocol addons the host installs by pasting an install link. The host can also connect one or more Prowlarr apps by address and API key, or Jackett and other Torznab apps. SmoothCast ships no torrent source of its own and does not check what an addon lists.
- **SuperQuiz** — a quiz easter egg in Settings. It may fetch questions from public services; only a browser on the SmoothCast computer can switch that off or on.
- **Speaker voices in the speech transcript (optional)** — installing the speech engine also fetches the more accurate Whisper `base` model (about 145 MB, MIT; it gives way to `tiny` if this computer cannot keep ahead) and [WeSpeaker ResNet34-LM](https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM) (about 27 MB, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), trained on VoxCeleb2), pinned by revision and SHA-256. It numbers different voices on this computer; it does not name anyone and keeps no voice data.
- **Subtitle support** — load an explicit .srt/.vtt/.ttml file, auto-match sidecars, choose an embedded MKV text track, or burn captions into H.264 video
- **Loudness normalisation (optional)** — EBU R128 programme (-16 LUFS) or album (-18 LUFS) targets with true-peak limiting (-1.5 dBFS) for transcoded audio; off by default, configurable in the Playback settings card, and never changes system volume
- **Queue ordering** — drag a row by its handle or use the arrow buttons to change playback order. Save the queue as an M3U playlist to keep that order for later.
- **Queue / Up Next and repeat-one** — advance or loop when the TV reports completion; old stream cleanup finishes before restarting
- **Reliable M3U playlists and resume** — atomic save/load, deduplication and missing-file handling; remembered positions never override an explicit rewind

## Release packages — PyInstaller

**PyInstaller is the canonical release packager** for native SmoothCast desktop
bundles. Existing Python-first setup scripts remain source/developer installation
paths. See the [packaging guide](docs/PACKAGING.md) for build requirements,
platform qualification, checksums and headless artefact checks. A Python wheel
is not a native desktop release, and unsigned CI builds still require real-device
qualification.

## Install — Python-first, all three desktops

**Python 3.10+ is the prerequisite for the canonical source launcher.** Download the repository ZIP, extract it to a folder, open a terminal in that folder and run:

```sh
python3 sc.py
```

On Windows, use `py -3 sc.py` if Python is installed through the Windows launcher. Git is not required for an extracted ZIP. The first run prepares the isolated runtime and registered application directory; native dependencies require network access and may require OS package-manager approval. Subsequent runs activate the registered installation. Archive sources cannot prove Git ancestry, so an existing registered installation is retained rather than silently overwritten.

The web room URL is printed in the terminal when available. If the service fails during startup, a local recovery web URL is printed instead. That page reports the failure and is not a functioning casting room. Ctrl+C stops recovery.

Platform-specific setup scripts under `setup/` remain available for explicit installation, dependency repair and Python provisioning. See [setup/README.md](setup/README.md). Native shortcuts open the installed `sc.py`. Version lookup remains side-effect free: `python3 sc.py --version` (Unix), `py -3 sc.py --version` (Windows). `python3 sc.py --help` lists the options and does nothing else.

**Cross-platform status:** Linux, macOS and Windows have automated setup and installed-wheel contracts. What is measured per system is in [platform status](docs/PLATFORM_STATUS.md). Physical receiver and packaged-install acceptance remain separate.

### FFmpeg compatibility

SmoothCast requires **FFmpeg 5.0 or newer** for its HLS encoding and
MKV decoder pipeline: it uses `-readrate` and the scale filter's
`force_divisible_by` option. A fast, bounded `ffmpeg -version` check runs
off the interactive control path **before any existing receiver is stopped** for a new
cast or HLS restart. An outdated, missing, hung or unrecognised FFmpeg build
produces an actionable error rather than a partially started stream.
The normal platform setup scripts provision FFmpeg; if your distribution
ships an older release, upgrade the FFmpeg package before casting.

### Development installs with pip

For development, install with `python -m pip install -e '.[dev]'` in an isolated Python environment. Native media tools are provisioned separately; the canonical source launcher or platform setup scripts remain the recommended first-install path. GTK is not required.

## Try it in 30 seconds (no TV needed)

```sh
python3 sc.py --demo
```

Demo mode starts the real app in a throwaway profile with generated sample
media (FFmpeg) and an in-process fake Chromecast. It is **loopback-only**: it
never discovers or contacts real receivers, never touches your settings or a
running SmoothCast, and deletes everything when you quit. It uses FFmpeg and a browser; no native window or display server is required.

> This README is a summary. See the [setup guide](setup/README.md), [manual](docs/SmoothCast_Manual.md) and [testing guide](docs/TESTING.md). Physical device claims require separate evidence.

## Cast targets, MKV codecs and subtitle files

**Google Cast-compatible receivers:** SmoothCast discovers Chromecast,
Google TV Streamer, Google TV / Android TV Cast receivers, smart TVs with
Google Cast built in, and compatible Google Nest displays through the catt
Google Cast backend. The receiver must actually expose Google Cast; a
generic Wi-Fi TV is not sufficient. If mDNS discovery fails, use the web page's **Add receiver**
control with the receiver's private-LAN IPv4 address, then select
it in the receiver list. A manual IP only targets Google Cast receivers,
not DLNA, AirPlay or Miracast. **AirPlay and Miracast remain unimplemented.**

**DLNA / UPnP MediaRenderer (beta):** SmoothCast also scans for
AVTransport-compatible DLNA renderers on the private LAN using SSDP. Choose an
entry labelled **DLNA · TV name · IP** in the receiver list, then cast.
The application supplies a temporary HTTP URL with an unguessable token and
byte-range requests; the TV fetches a progressive MP4 from your machine.
Playback, pause, stop, seek and optional volume controls use UPnP SOAP, **not**
the Google Cast backend. A receiver must advertise a compatible DLNA
AVTransport service; some TVs with only UPnP *media browsing* are not
MediaRenderers and will not be listed.

If a receiver reports HTTP media formats through ConnectionManager, SmoothCast
checks that the list allows MP4 before replacing an active cast. Receivers that
return no usable format information can still use the normal MP4 path.

For compatible H.264/AAC MP4 files, DLNA playback starts directly. An MKV
with compatible tracks is remuxed to a temporary MP4; incompatible codecs,
non-default audio tracks or selected subtitles require full FFmpeg
transcoding and burn-in **before playback starts**. With Dialogue or Night
selected, known surround layouts are mixed to stereo with extra weight on
the centre channel and no LFE contribution. For long films preparation can
take significant time and disk space (roughly twice the source-file size must
be available). The application checks local free space, refuses a conversion
larger than the scratch cap (`cache_cap_mb` in `~/.config/cast-control/config.json`,
default 8192 MB, `0` = unlimited) before FFmpeg starts, sweeps scratch left by a
crash (`smoothcast-dlna-*` in the system temp directory, once older than 10
minutes) at the next startup, and reports conversion errors. FFmpeg runs at below-normal priority (nice 10 on Linux/macOS, `BELOW_NORMAL_PRIORITY_CLASS` on Windows) so the desktop stays responsive during software encodes; set `"lower_ffmpeg_priority": false` in the same config file to opt out. The DLNA target path currently uses normal playback speed and no video
rotation; it applies the selected sound profile's surround downmix and the
per-film audio delay, without the Dialogue/Night compressor chain; Chromecast still supports its own
transcode and audio processing. SRT/ASS burn-in on DLNA depends on libass
support in your FFmpeg build.

The DLNA media HTTP listener binds only to the specific private LAN IPv4
interface routed to the selected receiver, never all interfaces. An invalid,
missing or unbindable local interface prevents a new cast and does not stop
another receiver's playback; loopback binding is used only by isolated tests.
Receiver IP and an unguessable per-session URL still restrict requests.
HTTP/1.1 requests also require a Host header matching the bound interface
(optionally including the port), so a malicious Host cannot use DNS rebinding
to fetch the film. Duplicate/mismatched Host headers are rejected; optional
HTTP/1.0 Host is retained for older DLNA devices. Connections time out after
15 seconds without socket activity, and oversized byte-range headers return
HTTP 416 without parsing unbounded integers. These guards do not replace
real-device protocol qualification or the remaining HLS hardening work.

DLNA discovery currently requires private IPv4 SSDP responses with a matching
HTTP device-description host. VPNs, Wi-Fi isolation and firewall rules may
prevent discovery or TV-to-computer HTTP connections. Stopping SmoothCast
also stops its private DLNA HTTP server, even if `keep_streaming` is on.

Each DLNA scratch directory has a process-held exclusive lease. FFmpeg inherits
that lease, so a concurrent SmoothCast startup never deletes an old-but-active
conversion or playback file. A crashed session's directory is reclaimed after
the stale-age threshold only once its lease can be acquired. Legacy directories
without a verifiable lease are kept rather than risking another active
instance's film. Windows inherits the lease handle through the explicit process
handle list and only sweeps the current user's LocalAppData `Temp` directory;
custom or shared Windows temp roots fail closed and remain untouched.
DLNA has automated protocol tests but **has not yet been verified on a real
television**; device-specific MIME/codec negotiation is a follow-up in
[GitHub issue #8 (SC-001)](https://github.com/gmanldn/smoothcast/issues/8).

**MKV/Matroska:** FFprobe detects embedded video/audio/subtitle streams.
Common video codecs H.264, HEVC/H.265, VP9 and AV1 and audio codecs AAC,
AC-3/E-AC-3, DTS, Opus and FLAC can be decoded and *transcoded* by a suitably
built FFmpeg into H.264 8-bit 4:2:0/AAC HLS for Cast. In software mode the
output is bounded to 1080p and high-frame-rate sources to 30 fps for older
receiver compatibility. The web page's audio track control lists
FFprobe-detected audio languages, titles, codecs and channel layouts.
Choose Auto or a specific track before casting. Explicit selection disables
direct passthrough and uses transcoded HLS; changing the track while casting
restarts the stream at the current source-film position. Per-film choices
persist through seeks and codec fallback. Actual playback
depends on the installed FFmpeg build and receiver; DRM-protected files
and some unusual encodings are not guaranteed.

**Subtitles:** the host can choose an .srt, .vtt, .ttml, .ass or .ssa file for the next film.
For external SRT files, SmoothCast recognises UTF-8 (with or without BOM),
UTF-16 little/big-endian (with or without BOM when identifiable), and legacy
Windows-1252. It verifies the captions and stages a private UTF-8 copy
(mode 0600 on POSIX) for both Cast receiver subtitles and FFmpeg burn-in.
The original subtitle file is never rewritten. Invalid or oversized (over
16 MiB) captions produce a visible error before starting playback.
For SRT/VTT/TTML, SmoothCast can send a separate caption track to the Cast
receiver; enable **Burn subtitles into video** when your TV does not display
it reliably. ASS/SSA always use burn-in, because catt does not accept them
as external receiver tracks. **Auto** chooses a same-name sidecar
(`Film.srt` or `Film.en.srt`) first, beside the film or in a `Subs` or
`Subtitles` folder next to it, and prefers full subtitles to a
forced-only file; otherwise it uses a compatible
embedded MKV text track. **Embedded (MKV track)** lets you choose a
particular track and language; an embedded track is burned into the
transcoded picture. PGS, VobSub and DVB bitmap tracks are decoded by FFmpeg
and overlaid with their authored palette and cue timing; they use software
encoding. Forced-only and multilingual tracks follow the same per-film and
language-preference rules as text tracks. Unknown subtitle formats fail with
a visible error instead of silently proceeding with another track. Bitmap
placement has not been qualified on physical receivers.

**Audio delay (lip-sync):** if the sound is ahead of or behind the picture, the
host uses the **Audio earlier** / **Audio later** buttons on the web page, or
**Shift+G** (sound 50 ms earlier) / **Shift+H** (50 ms later). The offset is
limited to ±5 s and is remembered per film. While casting over HLS or DLNA the
stream restarts at the current position. A non-zero delay needs a transcode
(DLNA re-encodes the audio), so it is not applied to direct play; the saved
value is used on your next cast. The FFmpeg arguments are covered by
`tests/test_audio_delay.py`; it has **not** been verified on a physical
receiver yet.

**Subtitles in the web players:** `/screen`, **Play Locally** and **Open & Play Locally** have a **Subtitles**
control for the track, timing in quarter seconds, size, place, background and, for a file in an old writing,
the letters. `/screen` and **Play Locally** show the film's own tracks and the files beside it: text,
styled .ass, Blu-ray, DVD and broadcast pictures, and closed captions inside the picture (CEA-608 only).
Pictures and styled text are drawn by the SmoothCast computer; when it is too busy, styled text falls back
to plain letters. The choice is kept on that device for the next film.

**Subtitles on a DLNA TV:** only tracks inside the film, never by themselves. The whole film is prepared
first while the TV plays on, and the page says about how long that takes. Checked with fake receivers only,
**not** on a physical TV.

**Subtitle delay:** if captions run early or late, use the subtitle delay
buttons on the web page, or press **G** (100 ms earlier) / **H** (100 ms later).
The offset is whole milliseconds, limited to ±30 s, and is
remembered per film. While casting over HLS or DLNA the stream restarts at the
current position so the new timing is burned in. A non-zero delay always burns
captions into the picture (a Cast receiver cannot time-shift a sidecar track),
so it needs the slower transcode path and is not applied to direct play; the
saved value is used on your next cast instead. Burn-in timing is checked with
real FFmpeg renders in `tests/test_subtitle_delay.py`; it has **not** been
verified on physical receivers yet. Streams resumed or seeked to a later
position also now draw burned-in captions at the correct film time. Bitmap
subtitle rendering uses FFmpeg's bitmap-subtitle video input to the overlay
filter; check that the installed FFmpeg build includes the needed decoder.

**Subtitle style:** set `"subtitle_style"` in the config file to `large`,
`high-contrast` (bold, on a translucent box) or `raised` (higher margin, clear
of overscan); `default` changes nothing. A preset burns captions into the
picture, so, like a delay, it needs the transcode path and applies from your
next cast or restart. It is applied only to plain-text subtitles (SRT, WebVTT,
embedded SubRip/mov_text); ASS/SSA keep their own authored styling. Presets are
checked with real libass renders in `tests/test_subtitle_style.py`. Styling
presets apply to text subtitles; bitmap captions retain their encoded palette
and placement. Choose a preset in the web page's subtitle appearance setting
or set the config value directly. Physical receivers have not been qualified.

### Language preferences

Set preferred audio and subtitle languages once in `~/.config/cast-control/config.json` and SmoothCast applies them to every film that has no explicit per-file track choice:

```json
{
  "preferred_audio_languages": ["ja", "en"],
  "preferred_subtitle_languages": ["en"],
  "language_overrides": {"some show": {"audio": ["fr"]}}
}
```

Languages are ISO 639-1/2 codes or English names (`en`, `eng`, `English`, `pt-BR`). The first preference with a matching audio track wins; commentary and audio-description tracks are used only if nothing else matches. **Forced** captions (foreign-language dialogue only) and **full** subtitles are handled separately: when the chosen audio is already in a preferred subtitle language you get that language's forced track, or no subtitles if it has none; when the audio is in another language you get the full track in your first matching language. If no preference matches, or none is set, the previous behaviour applies unchanged (the file's default audio; forced, then default, then English subtitles). An override applies to files named like `Some.Show.S01E02.mkv` and replaces only the lists it sets; files without an episode marker are films and never match one. A track you pick by hand always wins; supported bitmap tracks (PGS, VobSub and DVB) participate in the same preference rules. There is no web control for this: edit the file.

### Automatic crop and deinterlace (opt-in)

Two detectors can clean up the picture before it is encoded for the TV. Both are **off by default** because detection adds a few seconds to a cast start. Turn them on in the web page's picture settings (**Check this film** previews what each would do to the selected film, for example "crop to 1920×800 (removes 26% of the picture)", without changing anything), or in `~/.config/cast-control/config.json`:

```json
{"auto_crop": true, "auto_deinterlace": true}
```

`auto_crop` samples three short windows with FFmpeg's `cropdetect` and crops only when most samples agree on one even, in-frame rectangle that removes at least 2% of the picture and keeps at least 40% of it (so dark scenes never produce a bad crop). `auto_deinterlace` runs a short `idet` field analysis and applies `yadif` only when most frames are interlaced **and** share one field order, so progressive video is never blurred. Detection is bounded (12 s per pass), cached per file so seeks and retries are free, and any failure means no filter is applied. The filters run before subtitles are burned in, apply to HLS and DLNA transcodes (not direct play or a copied DLNA stream), and make a hardware encode download frames to the CPU for the filter. Tests that run real FFmpeg on synthetic clips are in `tests/test_video_policy_ffmpeg.py` (set `SMOOTHCAST_REAL_FFMPEG=1`; CI does).

## The web interface

The service has no native window. `sc.py` opens the web page in your browser; phones and other computers use the address it prints. The page holds Now Playing, a preview, transport and volume, the receiver choice, the queue, Find, the shared room and settings; host-only controls (folders, playlists, bookmarks, sleep timer, diagnostics) appear on the SmoothCast computer. See the [manual](docs/SmoothCast_Manual.md) for each pane.

Accent colour and interface density are stored as `"accent"` and `"density"` in `config.json` and can be changed from the web settings.

## MKV decoder preflight

On the first cast of an MKV, SmoothCast checks the film **before stopping the
currently playing TV**. FFmpeg decodes a short (0.8-second) sample using the
selected audio stream and any required text subtitle filter, encodes it
privately to H.264/AAC, then FFprobe verifies that real video frames were
produced. Temporary media/captions are deleted after the check. A clear
local error is shown if a decoder, audio track, subtitle filter or encoder
is missing; no cast command is sent for a failed preflight.

Successful checks are cached for the running service by media size/mtime, subtitle
size/mtime, audio choice and burn/embedded subtitle selection. Changing the
file or track triggers a new check. This can add up to 20 seconds on a first
cast, but repeated unmodified films skip the dry run. **A passed local
preflight is not a guarantee that a particular TV, GPU or network can cast**
the stream; it validates the software decoding and selected subtitle path.

## Playback reliability

If VAAPI stalls and the software retry then succeeds, SmoothCast records that in `~/.cache/cast-control/hw_encoder.json` (keyed by the ffmpeg binary, render device, DRM driver and kernel) and skips the 15 s hardware wait on later casts. Hardware is tried again after 10 minutes, then after an hour, then once a day if it keeps failing, so one failed start does not switch it off for long; upgrading ffmpeg or the kernel re-probes automatically, and a hardware start that works, or `smoothcast --reprobe-encoder`, clears the record. A film the chip cannot read makes the encoder stop by itself; the processor then reads that film while the chip still makes the new video, or converts it all in software if that fails too. SmoothCast remembers the film's way until it restarts, and other films use the chip as usual. Speed and rotation selections are preserved if the VAAPI encoder stalls and restarts with the software encoder. For faster/slower playback, FFmpeg reads input at the selected speed (`-readrate`) while rescaling video and audio presentation timestamps. The seekbar, saved position and live device/encoder feedback remain in source-video seconds. Changing speed during direct play transparently starts a transcode of the selected video.

Stop and Pause remain available while the TV consumes a completed HLS buffer. SmoothCast also rejects outdated device replies and avoids switching TV targets mid-cast. A saved direct cast is only reattached when the Chromecast still reports compatible playback.

The portable unit tests and syntax checks can be run by hand through [Verify SmoothCast](https://github.com/gmanldn/smoothcast/actions/workflows/verify.yml). Real Chromecast playback still needs a check on hardware.

## Opening media from another directory

Running `./sc.py relative-film.mkv` from a media directory resolves the filename against that directory, not the checkout, so a same-named file in the checkout cannot replace a missing caller file. Absolute paths and `file://` media URIs keep their original meaning.

## Command-line control (headless)

Control a **Chromecast** without the web page — no display or desktop session is needed, so it works over SSH and in scripts:

```sh
smoothcast cast Film.mkv -d "Living Room"            # direct play if compatible, else transcode
smoothcast cast Film.mkv -d 192.168.1.50 --offset 1:02:03 --subs Film.en.srt
smoothcast pause|resume|stop -d "Living Room"
smoothcast seek 1:30 -d "Living Room"                # seconds, MM:SS or HH:MM:SS
smoothcast status -d "Living Room" --json
```

Give the receiver with `-d/--device` (name or IPv4) or the `SMOOTHCAST_DEVICE` environment variable. `cast` also takes `--mode auto|direct|transcode`, `--quality`, `--audio`, `--no-subs` and `--title`; it replaces any earlier SmoothCast-owned cast and leaves the stream running after the command returns. `stop` also ends SmoothCast's own encoder, server and catt processes for that cast. Seeking a live transcode restarts the encoder at the new position with the same settings, as the service does.

`--json` prints exactly one object: `{"ok": true, "command": "status", "state": "PLAYING", "position": 65.0, ...}` or `{"ok": false, "command": "pause", "error": "failed", "message": "..."}`; human-readable output goes to stdout on success and errors to stderr.

| Exit code | Meaning |
| --- | --- |
| 0 | success |
| 1 | the operation failed (receiver or catt refused it, or the cast did not start) |
| 2 | usage error: bad arguments, time or no receiver given |
| 3 | receiver unreachable or offline |
| 4 | media problem: file missing, unreadable or unsupported |

DLNA renderers are not supported from the command line yet, and a real-receiver check of these commands is device-pending. Portable tests run them against mocked receivers.

## Local control API (opt-in, for Home Assistant and scripts)

A small headless HTTP API controls a Chromecast without the web page. It is **off by default**: nothing listens until you run it yourself, and it is separate from the web room.

```sh
smoothcast --control-api token          # creates ~/.config/cast-control/control_api_token (0600) and prints it
smoothcast --control-api serve          # 127.0.0.1:8800, casting disabled
smoothcast --control-api serve --bind 192.168.1.20 --port 8800 --media-root ~/Videos
```

Security: every request needs `Authorization: Bearer <token>` (compared in constant time; the token may also come from `SMOOTHCAST_CONTROL_TOKEN`, at least 16 characters). `--bind` accepts only loopback or a private LAN IPv4 address, never `0.0.0.0` or a public one. No CORS headers are sent, so web pages cannot call it. `POST /v1/cast` is refused unless `--media-root DIR` is given, and then only files inside those directories (after resolving `..` and symlinks) can be cast. Request bodies are limited to 64 KiB, one receiver command runs at a time, and the server logs method, path and status only, never tokens. It speaks plain HTTP: keep it on loopback or a trusted LAN, or put a TLS proxy in front.

| Endpoint | Body or query | Result |
| --- | --- | --- |
| `GET /v1/health` | none | `{"ok": true, "version": "v1.0.60"}` |
| `GET /v1/status?device=NAME` | `device` | state, position, duration, title, volume, muted, session |
| `POST /v1/pause`, `/v1/resume`, `/v1/stop` | `{"device": NAME}` | `{"ok": true, ...}` |
| `POST /v1/seek` | `{"device": NAME, "time": 90 or "1:02:03"}` | new position and method |
| `POST /v1/cast` | `{"device": NAME, "file": PATH, "mode", "offset", "subs", "no_subs", "quality", "audio", "title"}` | stream details |

Errors return `{"ok": false, "command", "error", "message"}` with HTTP 400 (bad request), 401 (token), 403 (cast not allowed or outside the media roots), 404, 405, 413, 422 (media), 502 (receiver refused) or 503 (receiver unreachable). `device` is a receiver name or IPv4, exactly as for the command line; DLNA renderers are not supported yet. Example: `curl -H "Authorization: Bearer $TOKEN" -d '{"device": "Living Room"}' http://127.0.0.1:8800/v1/pause`. A real-receiver check is still pending; the API is covered by portable tests with fake handlers.

## Shared room

The service starts an authenticated, browser-based shared room. Open the
address `sc.py` prints (or scan the QR code). Joining is open by default on the
trusted home LAN: enter a display name and you appear in the presence list, able
to add videos to the shared queue, vote, reorder or remove titles, start a film,
skip forward/back and use play/pause, seek and volume (guest volume is limited
to 60%). An optional **House PIN** can be turned on by the host when people you
do not trust use the Wi-Fi. See the [shared room guide](docs/LAN_PORTAL.md) for
joining, security and verification details.


## Playlists, resume and safe playback transitions

**Save playlist** writes an atomic local `smoothcast_playlist.m3u` under your home directory. **Load playlist** (host only) accepts M3U comments and relative paths, skips missing/unavailable entries and removes duplicates without changing the loop setting.

Opening a previously watched video can resume from its saved position. An intentional jump to **00:00** always goes to the start; automatic Up Next also starts the next film at zero. Direct Chromecast playback seeks to the remembered position, falling back to the transcoder if the receiver cannot seek.

When one film finishes, SmoothCast holds incoming cast commands until the old server and HLS files have been cleaned up, avoiding overlap between sessions. Once the TV reports that a movie ended, cleanup does not send an unnecessary second Stop command that might interrupt other playback.

**Bookmarks** save named positions in the current local film. They survive restarts and file moves because each marker is tied to a SHA-256 content fingerprint rather than the path; opening a bookmark on different media is refused. The host can add a marker at the current position, jump to a saved marker, or clear all markers. Bookmark names and positions are bounded and validated when configuration is loaded.

**After a restart** the web room's queue comes back. After a short restart (under 10 minutes), a queued YouTube video still on the same TV is followed again without reloading it. A file added through the web room that was playing resumes only within 30 minutes and only when the TV is shown to be free; when unsure, SmoothCast sends the TV nothing.

## Desktop launcher

Setup registers a shortcut that runs the installed `sc.py` (Linux XDG desktop entry `local.cast-control.desktop`, a macOS app bundle, a Windows Start Menu link). Opening it starts or attaches to the service and opens the web page. To repair the Linux entry, run from your checkout, without `sudo`:

```sh
bash setup/linuxsetup.sh
python3 scripts/install_desktop.py --check
```

## Desktop media controls (MPRIS2)

On Linux, SmoothCast publishes an MPRIS2 player (`org.mpris.MediaPlayer2.smoothcast`) on the session bus, so the desktop's media widget and media keys (play/pause, next, previous, seek) control the current cast without focusing the browser. Metadata (title and length) and the live position are exposed. Another application's cast is never controlled: when SmoothCast does not own playback the player reports `Stopped` and exposes no controls. MPRIS2 is Linux-only and best-effort — a missing session bus is ignored, and the service runs normally. The mapping is covered by portable tests with a fake bus plus one real private-`dbus-daemon` round trip; a desktop media-widget check is still pending.

## Streaming reliability and local-network safety

HLS HTTP/1.1 requests require a Host header matching the exact listening
interface IP (loopback or the receiver-routed LAN address), optionally with
the port. Duplicate or mismatched Host headers return HTTP 400 to prevent
DNS-rebinding attacks. Old HTTP/1.0 clients may omit Host. Handler sockets
have a 15-second inactivity timeout to prevent idle clients from indefinitely
occupying a thread. Keep the receiver allowlist and per-generation token as
separate security controls. Physical Chromecast qualification is still needed.

The HLS server prefers port 8767 (set `"hls_port"` in `config.json` to use another, 1024–65535). If another program holds that port SmoothCast uses the next free one in 8767–8798, passes it to the server, the stream URL and `session.json`, and reuses a kept-alive SmoothCast server wherever it is listening; if every port is taken the cast fails with a clear error. `smoothcast --network-check` probes the port of the active stream. The server listens on its port for Chromecast access, but **only on loopback plus the single LAN interface chosen for the receiver's route — never `0.0.0.0`** — and answers `403 Forbidden` to every client except the receiver and loopback (loopback keeps `/_smoothcast/health` working). The allowed receiver and the **active stream generation** (a random 128-bit token in the playlist and segment names) are published in `~/.cache/cast-control/server_access.json` before each cast and re-read per request, so a server kept alive by *Keep streaming* follows the new receiver; a kept server bound to a different interface is replaced only after its PID is verified as SmoothCast's own, otherwise the cast is refused with an actionable error. IPv4-mapped IPv6 clients are judged by their IPv4 address, public addresses are never allowed, and when the receiver's address is unknown (a cast selected by name) only private-LAN clients (RFC 1918 / link-local) are accepted. A real Chromecast must still be confirmed to play the stream (device-pending). It serves only the active generation (`movie-<token>.m3u8`, `segment-<token>-N.ts`): any other token, a previous cast's URL and the old fixed `/movie.m3u8` name get 404, and stopping a cast revokes its token. HLS media responses are HTTP/1.1 with `Accept-Ranges`, ETag/Last-Modified validators, single or suffix byte ranges (206 with an exact `Content-Range`) and RFC 7233 `416` + `Content-Range: bytes */len` for invalid or unsatisfiable ranges. It exposes only the generated playlist and segment media. Internal `session.json`, logs, staged subtitles, and directory listings are inaccessible. HLS responses omit cross-origin wildcard headers; native receiver playback must be qualified on hardware. SmoothCast checks a dedicated health endpoint before reusing a server; a port conflict produces an actionable error instead of silently streaming from the wrong process. Failed startup or seek-restart attempts clean up child processes, and restored sessions verify Linux PID ownership before terminating saved processes.

Run `python3 -m unittest discover -s tests -v` for the HTTP server and streamer regression tests.

## Sleep timer

The host's sleep timer stops the active SmoothCast session after the selected interval (15–60 minutes). The deadline is saved across service restarts, and can be cancelled with **Off**. The service must remain running for the timer to fire.

On a Google Cast receiver the volume fades out over the last `sleep_fade_seconds` (default 30, `0` disables, maximum 600; set in `~/.config/cast-control/config.json`) before playback stops. The receiver's original volume is read once at the start of the fade and restored after the cast has stopped, or immediately if you cancel or re-arm the timer; changing the selected receiver abandons the fade without touching the new one. A receiver whose volume cannot be read is left alone. DLNA renderers are not faded (no readable volume), and a crash or force-quit during a fade leaves the volume lowered until you raise it.

## Clean startup and orphan recovery

When a new SmoothCast service starts, it recovers from any old crashed session. Linux process checks identify only this user's SmoothCast-owned HLS server, FFmpeg encoder, FFmpeg audio-monitor and ffplay preview helpers. The check verifies command-line signatures and process start times before sending SIGTERM, escalating only stubborn verified leftovers. This is not a blanket kill of other FFmpeg, Python or catt jobs.

The recovery clears stale HLS playlist/segments, progress metadata and orphaned audio-meter scratch directories. Configuration, diagnostic logs and video files are retained. An existing cast deliberately left playing through **Keep streaming after closing** (`keep_streaming`) is preserved and reattached normally; a direct cast keeps its session record but drops unused HLS output. Launching again attaches to the running service and never repeats cleanup. `--self-test` also skips recovery to avoid disturbing your running session.

Startup recovery reports its actions in the terminal and the activity log. Pure-Python regression checks: `python3 -m unittest tests.test_startup_cleanup -v` (or the complete suite with `python3 -m unittest discover -s tests -v`).

## Canonical version and build identity

`src/version.py` is the **single authority** for the SmoothCast release: `MAJOR.MINOR.PATCH` is constructed once and imported throughout the running application. The exact Git commit SHA identifies individual development changes; do not treat each small commit as a separate release.

To inspect the installed version **without starting the service or the virtual environment**, run:

```sh
smoothcast --version
# or sc --version
# or python3 src/version.py
```

The web page shows the **running version** of the SmoothCast service. Python modules are never hot-reloaded; an on-disk change takes effect after the service restarts.

**Every integrated develop build** has a stable identity shown in the web room, screen and nodes headers: `vX.Y.Z - YYYY-MM-DD HHMMSS - Codename`. The **committer date** is normalized to UTC with second precision. The mnemonic combines a SHA-derived adjective with a weapon indexed by PATCH, so consecutive PATCH releases always change their name. A same-second timestamp can legitimately tie; the strict version and full SHA distinguish the builds. Installed source copies record the timestamp alongside the exact revision marker. Legacy minute/date-only markers are never given invented precision. Missing provenance is marked Unknown. Running identity remains frozen until restart; the full SHA is authoritative (`smoothcast --build-id`).

CI includes `tests/test_version_integrity.py` to check the canonical source, CLI output, UI wiring and documentation; do not maintain a second hardcoded "Current: X.Y.Z" version elsewhere.

## Safe, opt-in update checks

**Installed copies update from the web only.** An installed SmoothCast pulls its next build from the official GitHub `develop` branch (a pinned HTTPS archive of an exact commit) and never reads your development checkout. Automatic updates are opt-in; activation on Windows and macOS is not yet proven. Details: [update architecture](docs/UPDATE_ARCHITECTURE.md).

Update checks are off by default (`"check_release_updates": false`), and `"release_check_verify": true` requires a trusted signature for discovery. The legacy `"auto_update"` and `"verify_updates"` keys are ignored.


## Runtime dependencies

Python 3.10+ is the only dependency users must install themselves. The platform setup scripts automatically detect or provision FFmpeg/ffprobe/ffplay, and install `catt` and the other Python packages inside the project virtual environment. GTK is not required. This still requires network access, a supported system package manager and permission to install system packages. Verify without modifying anything using `--check`.

## Token-efficient coding agents

SmoothCast includes project-scoped [Caveman](.kilo/skills/caveman/SKILL.md)
(concise technical responses) and
[Ponytail](.kilo/skills/ponytail/SKILL.md)
(minimal complete diffs) instruction skills. The root
[AGENTS.md](AGENTS.md) has been reduced by **88% in characters**;
the original instructions remain intact in
[docs/AGENT_REFERENCE.md](docs/AGENT_REFERENCE.md).
See [agent token efficiency](docs/AGENT_TOKEN_EFFICIENCY.md) for
measurement limitations and optional official upstream plugins. These
repo-local instructions do **not** install a proxy, change user
credentials or add SmoothCast runtime dependencies.

## Testing — never steal desktop focus

Normal regression testing is intentionally **headless**, even if a developer
has an active Wayland or X11 session:

```sh
python3 -m compileall -q src scripts setup tests
ruff check src scripts setup tests sc.py setup.py
python3 -m pytest -q tests   # full lane: MINOR/MAJOR bumps only
```

Patch progress takes the fast lane; the full portable suite is required only
for MINOR/MAJOR releases. CI applies the same policy via
`scripts/ci/test_scope.py`. These commands do not launch SmoothCast or bring an
existing window to the foreground. Pytest marks its subprocesses with a GUI
refusal flag, and direct `--self-test` on the normal launcher is refused before
bootstrap.


**Version coverage:** On the full lane, GitHub Actions runs the **entire**
portable pytest suite and Python syntax check using both Python **3.10** (the
published minimum) and Python **3.13** (the primary development interpreter). Unlike bare
`unittest discover`, pytest collects both `unittest.TestCase` methods
and standalone `test_*` functions. The separate cross-platform setup
matrix intentionally uses
`python3 -m unittest discover -s tests -p "test_setup_bootstrap.py" -v`
for installer-only contracts; it does **not** replace the full portable suite.

`python3 scripts/test_gui_isolated.py` is left over from the removed GTK window:
it targets `src/cast_control.py`, which no longer exists, so it is not a
current check. It never uses the desktop's `DISPLAY` or `WAYLAND_DISPLAY`.

## Architecture

```
sc.py                 # canonical launcher: starts or attaches to the service, opens the web page
setup/                # platform installers, bootstrap, updater and shortcuts
src/sc_core_daemon.py # windowless service
src/cli.py            # installed `smoothcast` / `sc` commands
src/portal*.py        # web room and web interface
src/streamer.py       # HLS transcode, direct play, FFmpeg chains
src/server.py         # HLS file server
src/castctl.py        # catt wrapper
src/audio_monitor.py  # audio level analysis
fakecast/             # in-process fake receiver for demo and tests
```

See [architecture](docs/agents/architecture.md) and [lifecycle](docs/MESH2_LIFECYCLE.md).

## Error log

Uncaught exceptions (main + background threads) and `Async.run` failures are appended to `errors.log` without rewriting the entire history per entry. The log keeps at most 10,000 recent lines/entries and 2 MiB of retained data, compacting atomically when it exceeds 4 MiB. Old oversized logs are read from a bounded tail only, and a single enormous error is truncated while retaining its beginning and final cause. It is gitignored at `~/.config/cast-control/errors.log`.

## Support diagnostics

SmoothCast can write a small, redacted support bundle for bug reports. It records the version, platform, tool versions (FFmpeg, catt), recent errors and the in-app activity log, while masking LAN IP addresses and reducing absolute paths and the home directory to basenames. Credential-like settings keys are redacted. The bundle is bounded to 256 KiB and written owner-only (0600).

```sh
smoothcast --diagnostics            # writes ~/.config/cast-control/diagnostics-<UTC>.json
smoothcast --diagnostics /tmp/sc.json
```

On the SmoothCast computer the web settings offer **Save diagnostics bundle**; **Report a problem** opens a prefilled GitHub bug form in your browser with only the SmoothCast version and a coarse operating-system label filled in; nothing is sent by the app, and you attach the saved diagnostics file yourself. The command works without a display or a working virtual environment, so it is usable even when setup has failed.

The bundle records the active receiver's **protocol and model** (no address or name) so reports are comparable. To share how SmoothCast behaves on your TV or Chromecast, use the **Device compatibility report** issue form; results are collected in [docs/DEVICE_COMPATIBILITY.md](docs/DEVICE_COMPATIBILITY.md).

The HLS server also keeps a **bounded `server.log`** in `~/.cache/cast-control/` (same size limits as the error log) recording failed requests (403/404), startup and bind failures; successful requests are not logged. Its redacted tail is included in the diagnostics bundle under `server_log`.

## License

SmoothCast is free software: you can redistribute it and/or modify it under the
terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version.

SmoothCast is distributed in the hope that it will be useful, but WITHOUT ANY
WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
PARTICULAR PURPOSE. See the GNU General Public License for more details.

You should have received a copy of the GNU General Public License along with
SmoothCast; if not, see <https://www.gnu.org/licenses/>. The full text is in
[LICENSE](LICENSE).

Copyright (C) 2026 gmanldn.

### Supporting SmoothCast

Every feature is free, with no paywall, under GPL-3.0-or-later. Support is optional and
buys no features or priority. It is not a charitable gift and is not tax deductible.
Payments go through Stripe-hosted links; SmoothCast never handles card details. See
[docs/FUNDING.md](docs/FUNDING.md).

## Configuration robustness

Saved preferences are validated separately for each key. If a configuration
contains a null recent-file list, a nonnumeric gain or an unknown audio profile,
SmoothCast falls back only for the invalid field and preserves valid neighbours.
Collection sizes and numeric ranges are bounded; nested defaults are copied
for each load. Reading the file never overwrites the user's original settings.
Implementation: `src/config_control.py`.

## Issues and improvement planning

**All unfinished features, regressions, device qualification and suggested
improvements live in [GitHub Issues](https://github.com/gmanldn/smoothcast/issues).**
There is no root Markdown backlog. Use the original `SC-001`–`SC-132`
identifiers to find migrated proposals and the `[P0]`, `[P1]` or `[P2]`
prefix to prioritise them. Items with code implemented but pending physical
TV/OS verification deliberately remain open.

The complete [issue workflow, provenance and historical recovery guide](docs/ISSUES.md)
explains where issues are stored, how to claim and verify them, and how to
preserve earlier research. Agents should start with
`python3 scripts/ticket_digest.py --next`, a bounded read-only index rather
than a second backlog. Contribute a new improvement using the
[GitHub issue template](https://github.com/gmanldn/smoothcast/issues/new/choose),
not by adding a second TODO document. Changes reach `develop` through pull
requests; `main` is owner-controlled and changes **only** when the owner
explicitly chooses to merge it. Agents do not promote or synchronise main.
