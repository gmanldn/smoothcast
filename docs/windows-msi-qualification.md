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
child issue per failure and link it here. Copy results into the MSI evidence section
below and one row per tested receiver in
`docs/DEVICE_COMPATIBILITY.md`; do not close #208 or #209 from this matrix alone.

## Windows MSI evidence (#535)

What the packaging workflow checked, and what stays unverified. Packaging run
[46215614937](https://github.com/gmanldn/smoothcast/actions/runs/46215614937)
passed on 29 November 2026 for source commit
`bc27f1944f352349f1d0eb7aec817a43841bbfd2` (version `2.3.567`, Windows
10.0.26100 hosted runner). The exact MSI SHA-256 was
`6c31783abd8c2442deb75042219e5b98d248599dec3d4f44d199b70603378d88`.

| Check | Where | Status |
|---|---|---|
| Payload manifest, WiX compile, MSI SHA-256 | `windows-2025` builder (`build_windows_msi.py`) | PASS; run 46215614937 |
| Install, repair, uninstall of the exact MSI, headless `SmoothCastCLI` probes | `windows-msi-install` (`smoke_windows_msi.py`) | PASS; run 46215614937 |
| A to B upgrade, downgrade rejection, settings bytes unchanged | `windows-msi-upgrade` (`msi_upgrade_matrix.py`) | PASS; run 46215614937 |
| Exit `3010`/`1641` | `msi_install_contract.py` | treated as not qualified, never plain success |
| Pristine offline VM with no Python, MSYS2 or FFmpeg | isolated VM | **not verified**; hosted sanitised-PATH run is not equivalent |
| Forced rollback, interrupted install | none | UNVERIFIED |
| GUI launch, Cast discovery, HLS reachability, local preview, firewall prompt | none | UNVERIFIED (#209) |

A headless MSI CI pass is not native GUI or receiver evidence.
