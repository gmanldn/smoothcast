# Windows FFmpeg provenance (#529)

**Status: BLOCKED on an owner decision.** No FFmpeg build is selected, so
`packaging/windows-ffmpeg.lock.json` does not exist and the MSI bundles no
media tools. Nothing below is a decision; every `PENDING` field must be filled
by the owner from the real upstream release, never guessed.

The staging code is ready: `scripts/packaging/stage_windows_ffmpeg.py` reads the
lock, verifies size and SHA-256 in constant time, rejects unsafe archive paths,
and stages only `ffmpeg.exe`, `ffprobe.exe`, `ffplay.exe` and declared DLLs.

## Decision needed (owner)

| Option | Meaning | Cost |
|---|---|---|
| A. GPL build with libx264 | Keeps the working software H.264 fallback. | The MSI must ship the GPL text, notices and a source offer or copy; check compatibility with the app's GPL-3.0-or-later licence. |
| B. LGPL build plus another verified software encoder | Lighter obligations. | Must prove the encoder chain still works; do not label an x264 build LGPL. |

Do not remove the working fallback just to simplify licensing.

## Lock record (fill from the real artifact)

| Field | Value |
|---|---|
| Distributor and maintainer | PENDING |
| Immutable FFmpeg version | PENDING (minimum release enforced by `src/ffmpeg_compat.py`) |
| Artifact filename and https URL | PENDING |
| Size in bytes | PENDING |
| SHA-256 | PENDING |
| Signature route, if published | PENDING |
| Full configure flags | PENDING |
| Licences and codec notices | PENDING |
| Declared DLLs, including ffplay SDL and display libraries | PENDING |
| Source distribution path or offer | PENDING |
| Security-update process | PENDING |

## Required capabilities (checked headless, never by launching preview)

`-version` for all three tools, x64 machine type, libass or `subtitles`, the
HLS muxer and the current audio filter chain, and a software H.264 encoder.
The check must name the exact missing feature.

## Next action

Owner picks A or B and a distributor, records the fields above, and adds the
lock. Then run the staging tests against the real archive and attach the
decision to #529 before declaring the MSI redistributable.
