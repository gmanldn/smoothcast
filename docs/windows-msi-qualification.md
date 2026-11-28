# Windows MSI qualification run sheet (#537)

Manual evidence sheet for one candidate MSI on a real Windows x64 desktop with a
physical receiver. Every row starts **BLOCKED**: no run has happened. Change a
row to PASS or FAIL only with evidence, and never write PASS for a step you did
not perform. Run on a disposable or snapshot machine you own, never on someone's
active workstation, and do not widen firewall rules to make a step pass.

## Candidate

| Field | Value |
|---|---|
| Date | not run |
| Source commit | not run |
| MSI SHA-256 and signer | not run (public release needs the final signed MSI from #536) |
| Windows build, CPU/GPU, VM or physical, non-admin user | not run |
| Receiver model and firmware | not run |

## Steps

| # | Step | Result | Evidence |
|---|---|---|---|
| 1 | Pristine state: no system Python, MSYS2, GTK or FFmpeg | BLOCKED | none |
| 2 | Offline install with `msiexec /i` and log; note prompts, SmartScreen, Defender | BLOCKED | none |
| 3 | Start Menu launch, second activation, no console, clean quit, `SmoothCastCLI.exe --version` | BLOCKED | none |
| 4 | Media: MP4 and MKV preview, seek, audio track, SRT and burn-in, bundled ffmpeg with no PATH | BLOCKED | none |
| 5 | Network: discovery, manual select, firewall first-run prompt, cast, seek, stop, volume, queue | BLOCKED | none |
| 6 | Negative paths: receiver gone, bad file, bad subtitle, no codec, low-end CPU | BLOCKED | none |
| 7 | Lifecycle: repair, upgrade from previous, refuse downgrade, uninstall, settings kept | BLOCKED | none |
| 8 | Edge cases: non-ASCII user and paths, non-admin, sleep and resume | BLOCKED | none |
| 9 | Evidence captured and scrubbed (no private IPs, media names, credentials) | BLOCKED | none |

## Release decision

Owner go/no-go: not decided. Allowed outcomes: UNSIGNED EXPERIMENTAL, SIGNED
BETA, QUALIFIED PUBLIC RELEASE. A green CI run is not this decision. Open one
child issue per failure and link it here. Copy results into the MSI section of
`docs/PLATFORM_STATUS.md` and one row per tested receiver in
`docs/DEVICE_COMPATIBILITY.md`; do not close #208 or #209 from this matrix alone.
