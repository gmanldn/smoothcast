# Platform status

Evidence snapshot: **9 December 2026**, promoted `test` version **2.6.820**,
commit [a1522548ba5d](https://github.com/gmanldn/smoothcast/commit/a1522548ba5dddfcc60a38f36fcf6ddfce0fc5a7),
[qualification run 48220905596](https://github.com/gmanldn/smoothcast/actions/runs/48220905596),
attempt 1. This is not qualification of 2.7.0 or any newer develop head.

| Platform | Exact automated evidence | Physical/native package evidence |
| --- | --- | --- |
| Ubuntu 24.04 | Native regression: 19,811 cases, 411 skipped, zero failures/errors; exit 0. Setup and installed wheel passed. | Physical receiver and native package lifecycle not established by this run. |
| Windows 2025 | Native regression: 19,808 cases, 1,011 skipped, zero failures/errors; exit 0. Setup and installed wheel passed. | Physical receiver and native package lifecycle not established by this run. |
| macOS 15 | Setup and installed wheel passed; native regression is advisory under owner #4754 for 2.7.0 preparation and exact 2.7.0. | No native full-suite pass asserted here; physical receiver unverified. |

All eight browser shards and both Linux portable Python 3.10/3.13 suites
passed in this qualification. The native macOS exception expires at 2.7.1;
it is not a general waiver. Native regression skips are not proof of the
skipped cases. See [release flow](RELEASE_FLOW.md) for mandatory gates.

## Remaining qualification work

2.7.0 must be allocated and qualified at its own exact SHA before CI promotes
it to `test`. Hardware interoperability remains tracked in #208/#209; fake
receiver and loopback browser evidence is not real-TV evidence. The owner
does not require missing physical equipment to block 2.7.0. See
[device compatibility](DEVICE_COMPATIBILITY.md).

The older packaging and encoder evidence below retains its original dates
and scope; it must not be attributed to the current candidate.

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

## Hardware encoder port evidence (#703)

Backends live in `src/hw_port.py`; `select()` degrades to the next ranked
backend and records the skip reason. Evidence is unit-level (injected probes,
`tests/test_hw_port.py`); native-device results are UNVERIFIED until a dated
row is added.

| Backend | Platforms gated in code | Probe | Unit evidence | Native device |
|---|---|---|---|---|
| VAAPI | Linux only | probed `/dev/dri/renderD*` nodes | yes | UNVERIFIED |
| NVENC | any (ffmpeg must list `h264_nvenc`) | `ffmpeg -encoders` | yes | UNVERIFIED |
| QSV | not macOS | `ffmpeg -encoders` | yes | UNVERIFIED |
| VideoToolbox | macOS only | `ffmpeg -encoders` | yes | UNVERIFIED |
| Software | all | none (final fallback) | yes | n/a |

`src/streamer.py` still uses its fixed VAAPI path; moving it onto `select()`
is the open slice.
