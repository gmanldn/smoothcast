# SmoothCast releases — PyInstaller is canonical

**Integration flow:** package changes are reviewed and tested on `develop`;
`main` receives release merges only. Keep the runtime version authority in
`src/version.py` and do not publish directly from an unqualified feature PR.

**Flatpak (experimental):** The source tree contains a fail-closed GNOME Flatpak recipe and offline structural CI test under `packaging/flatpak/`. It is **not a qualified installable release**; [Flatpak prerequisites, build procedure and blockers](FLATPAK.md) document what is missing (bundled FFmpeg and Debian/Fedora install qualification). Do not list it as a supported package until #263 is validated.

**Use PyInstaller for distributed applications.** A Python wheel is still
validated for library/install contract tests; it is not the end-user release
format. The existing `setup/linuxsetup.sh`, `setup/macsetup.sh` and
`setup/winsetup.bat` remain source/developer setup paths, not release packaging.

## Build on the target operating system

PyInstaller does **not** cross-compile; GTK4/libadwaita and PyGObject must be
importable by the *same native Python* that runs PyInstaller. See
[setup instructions](../setup/README.md) for OS-native dependencies.

```sh
# First install the platform native GTK4/libadwaita/PyGObject runtime.
python -m pip install -e '.[packaging]'
python scripts/build_release.py --check
python scripts/build_release.py
```

Use a virtual environment with `--system-site-packages` if GTK bindings are
distro/Homebrew/MSYS2-managed. On Windows, use MSYS2 UCRT64 Python for both
PyGObject and PyInstaller; do **not** mix it with python.org CPython.
Use pacman for native PyInstaller, Pillow and zeroconf: UCRT64 pip may
otherwise attempt unsupported source builds instead of Windows wheels. On macOS,
use the Homebrew Python matching the installed PyGObject. Builds use
`packaging/SmoothCast.spec` and the canonical release version in
`src/version.py`; neither spec nor build script increments it.

Output is `dist/SmoothCast/` with `SmoothCast` (windowed application on
Windows/macOS) and `SmoothCastCLI` (console diagnostics). macOS also creates
`dist/SmoothCast.app`. Distribute the **whole** onedir folder or .app,
not the binary copied out of it. Assets, Python dependencies, CATT/yt-dlp,
GTK4 GI hooks and Adwaita theme are included by the spec. Generated native
icons use the source-controlled application PNG. Build and dist directories
are ignored by Git.

## Runtime and safety

- The frozen application dispatches `--_smoothcast-hls-server` to its own
  isolated HTTP server and `--_smoothcast-catt` to the bundled CATT CLI.
  A frozen `sys.executable` is **not** a Python interpreter: never pass it
  a `.py` pathname, nor silently substitute a system `catt`.
- `SmoothCastCLI --version` and `--_smoothcast-package-check` are headless.
  Packaging verification checks these, CATT `--help`, the `--_smoothcast-media-probe`
  JSON contract (exit 0 iff every tool is usable), bundle icon hash, and
  importable GTK4/libadwaita **without creating a window or touching a TV**.
  The build script automatically fails on a broken artefact.
- Windows media-tool layout (#530): a frozen Windows build runs only
  `<folder with SmoothCast.exe>/ffmpeg/{ffmpeg,ffprobe,ffplay}.exe`, resolved by
  `src/media_tools.py`, and never searches PATH. A missing or relocated tool
  fails with `ffmpeg.bundled_missing`. Source checkouts and the Linux/macOS
  bundles keep using PATH.
- The Windows MSI and zip include one fixed, verified FFmpeg build with its
  licence and source details; see [Windows FFmpeg provenance](windows-ffmpeg-provenance.md).
  `--_smoothcast-media-selftest` proves the installed copy can check and convert a film.
- On Linux and macOS, FFmpeg, ffprobe and ffplay are **still native external
  executables**, not redistributed in the bundle. Install compatible versions on the host
  and ensure they are on PATH. This avoids silently changing FFmpeg's
  licensing/distribution obligations. Gtk's native GStreamer backend and
  hardware drivers can require host libraries/plugins; packaging success does
  not prove every decoder or preview mode.
- Do not treat a wheel/syntax check, CATT help, headless typelib import, or
  a Linux runner build as Windows/macOS GUI or Chromecast qualification.
  Check actual launch, icon, UI, local preview, FFmpeg, subtitles, casts and
  single-instance behaviour **on each OS and physical receiver**.

`python -m pytest -q tests/test_frozen_runtime.py` exercises child dispatch
without launching helpers. The `Package SmoothCast` workflow builds/test-smokes
native artefacts and retains them as downloadable CI artefacts, but does not
publish a signed release or automatically run the GUI. Code signing,
notarisation, Windows signing/installer generation and hardware qualification
remain separate release gates. See GitHub issue #192.

Reference: https://pyinstaller.org/en/stable/spec-files.html

## Windows payload manifest (issue #528)

After the Windows build, `scripts/ci/verify_windows_payload.py --dist dist/SmoothCast
--write-manifest` writes `payload-manifest.json` (schema, `windows-x64`, release
version, and each file's forward-slash path, size and SHA-256, in sorted order, so
the same tree gives the same bytes) and verifies it. It reads files and PE headers
only and never runs the application. It reports, by file name: changed, missing or
unlisted files; links and case-duplicate paths; any binary that is not x64; a GUI
`SmoothCast.exe` or console `SmoothCastCLI.exe` with the wrong subsystem; imported
DLLs that are neither Windows system files nor in the payload; and launch files
that point at the build machine (MSYS2). The CI step is advisory until the first
native run confirms the system-DLL allow-list in `scripts/ci/windows_payload.py`.
The bundled FFmpeg files are covered by the same manifest.

## Windows MSI build (issue #534)

On Windows x64, from the MSYS2 UCRT64 Python that built the payload:

```sh
dotnet tool install --global wix --version 6.0.2   # once per build machine
python scripts/build_windows_msi.py --check
python scripts/packaging/stage_windows_ffmpeg.py --out build/windows-ffmpeg
python scripts/build_windows_msi.py --media-dir build/windows-ffmpeg   # unsigned test MSI + SHA-256
```

CI exports `SMOOTHCAST_WIX` to the absolute `wix.exe` path because the msys2
shell does not inherit runner PATH additions; the script also accepts `wix`
from PATH.
The one command validates the UCRT64/GTK/PyInstaller/WiX prerequisites, calls
`scripts/build_release.py` once, stages FFmpeg (`--media-dir`, the folder made by
`scripts/packaging/stage_windows_ffmpeg.py`) and refuses to build unless it is
exactly what `packaging/windows-ffmpeg.lock.json` names,
freezes and verifies `dist/SmoothCast/payload-manifest.json`, generates
`build/msi/Payload.wxs`, runs pinned WiX v6 against
`packaging/windows/Product.wxs`, reads the result back with
`wix msi decompile`, and writes exactly `dist/SmoothCast-<version>-x64.msi`
plus a standard `sha256sum`-format `.sha256` file. The MSI carries the
verified Git commit in `SMOOTHCAST_SOURCE_REVISION`; a dirty tracked tree
fails the build. Failures and failed verification delete the temporary MSI
and leave any existing canonical MSI untouched.

`--skip-pyinstaller` reuses `dist/SmoothCast` only after verifying its
manifest version and every hash, so CI can build the MSI after the normal
native package step. `--json` prints one machine-readable summary; `--check`
builds nothing. The default Manufacturer is `SmoothCast`; the owner-approved
publisher identity replaces it at signing (#536). WiX v6's Open Source
Maintenance Fee terms need the owner's review before any revenue-generating
use.

The output is an **unsigned CI test artefact**. The `Package SmoothCast`
workflow builds on manual dispatch and on `develop` pushes that touch the
workflow, native packaging inputs, MSI lifecycle harnesses, or frozen-runtime
checks. `Package SmoothCast release tag` calls the same reusable workflow for
`v*` tags. These runs upload artefacts but do not sign or publish a release.

## Windows MSI lifecycle matrix (issue #535)

`scripts/ci/smoke_windows_msi.py` installs, repairs and uninstalls the exact
built MSI on a **separate disposable GitHub-hosted Windows worker** (the
`windows-msi-install` job), then runs bounded headless `SmoothCastCLI` checks
from a sanitised PATH. It writes `dist/windows-msi-test-results.json` (source
commit, version, SHA-256, OS, per-operation result) and refuses to mutate
anything unless `SMOOTHCAST_TEST_CONTEXT=1` and the runner is disposable.
`scripts/ci/msi_install_contract.py` holds the pure primitives: candidate
SHA-256 verification, noninteractive `msiexec` argv, and a deadline that treats
`3010`/`1641` as *not qualified* rather than success. Nothing opens a GUI,
touches a receiver or changes the firewall.

Each stage has its own time limit (`scripts/ci/stage_watchdog.py`). A stage that fails
or times out writes the list of running processes and window titles, and only processes
the check started are stopped. The evidence is uploaded as `*.progress.log` and
`*.processes.log`. There is no automatic retry. If the hosted machine itself is lost,
nothing can be uploaded; GitHub then shows the job as cancelled with no log.

`build_windows_msi.py --fixture-version X.Y.Z` builds temporary A/B fixtures
with an increasing ProductVersion and the same permanent UpgradeCode **without
editing `src/version.py`**; fixtures are never published.
`scripts/ci/msi_upgrade_matrix.py` consumes those fixtures on a disposable
Windows target: create or snapshot the disposable user's `config.json`, install A,
assert the registered DisplayVersion, upgrade to B, reject a downgrade and uninstall.
Each stage verifies the user settings bytes are unchanged; the original fixture state
is restored after the run. It writes
`dist/windows-msi-upgrade-results.json`, reuses the `msi_install_contract`
primitives, and its `--dry-run` emits the untested contract off Windows.

The pinned CI run [46215614937](https://github.com/gmanldn/smoothcast/actions/runs/46215614937)
passed both lifecycle jobs on Windows 2025 (`10.0.26100`): install, repair,
uninstall, A-to-B upgrade, downgrade rejection, and settings preservation. The
reports identify source commit `bc27f1944f352349f1d0eb7aec817a43841bbfd2`,
version `2.3.567`, and MSI SHA-256
`6c31783abd8c2442deb75042219e5b98d248599dec3d4f44d199b70603378d88`.
This evidence is from a disposable hosted worker; a pristine offline VM,
forced rollback, and native GUI/Cast qualification remain unverified.

The Windows builder stages two consecutive MSI ProductVersions from the
canonical source version in `build/msi-fixtures/a` and `b`, reusing the
verified frozen payload. Their builder SHA-256 sidecars travel in a separate,
short-retention CI artifact (`smoothcast-windows-upgrade-fixtures`), never in
the distributable MSI/ZIP artifact. The independent `windows-msi-upgrade`
hosted worker verifies both sidecars and executes the full upgrade sequence,
uploading its report and installer logs even on failure. This is a blocking
job for the packaging workflow, not a gate on ordinary develop pushes.

Still separate: native execution evidence for the exact workflow revision,
config persistence and forced rollback coverage, signing (#536/#538), approved
bundled media (#529), and physical-device qualification (#537).
A headless MSI CI pass is **not** evidence of a verified native GUI, HLS
reachability, local preview or Cast.

## Unsigned macOS disk image (issue #556)

The native `macos-15` package job produces `dist/SmoothCast.app` with
PyInstaller, checks its headless package contract, archives the existing
`smoothcast-darwin.tar.gz`, and creates `smoothcast-macos.dmg` using Apple's
`hdiutil`. Both archives have adjacent `.sha256` files. The build deliberately
never starts GTK or contacts a receiver.

The app brings its own `ffmpeg` and `ffprobe` and runs no others (#10800).
`packaging/macos-ffmpeg.lock.json` pins every source by size and SHA-256, and
`scripts/packaging/build_macos_ffmpeg.py` builds them with no library from Homebrew.
To update one, change its version, size and SHA-256 there; the package job then
rebuilds and runs the subtitle, HDR and video-policy tests with the result. Each
release carries `smoothcast-macos-ffmpeg-source.tar.gz`: the sources, the lock and
the script, as the GPL asks.

For local macOS packaging:

```sh
brew install nasm meson ninja pkgconf autoconf automake libtool
python3 scripts/packaging/build_macos_ffmpeg.py
python3 scripts/build_release.py
python3 scripts/ci/build_macos_dmg.py
shasum -a 256 -c dist/smoothcast-macos.dmg.sha256
```

The unsigned DMG is a **CI test artefact**, not a notarised release.
Users may encounter macOS Gatekeeper warnings. Do not recommend disabling
Gatekeeper globally. A public release requires signing embedded executables
and the bundle with the appropriate Developer ID identity, validating the
hardened runtime and entitlements, notarising the distributed DMG with Apple's
notary service, stapling tickets, and verifying with `spctl`/stapler on macOS.
Credentials must be provisioned as CI secrets, never committed. Physical
macOS GUI and receiver checks remain a distinct gate in issue #264.


## Ubuntu LTS amd64 test installer (#8400)

The manually dispatched **Ubuntu LTS test .deb** workflow is a test-artifact
path, not stable release authority. Dispatch only from integrated `develop`,
pin its full SHA and supply the reviewed runtime dependency list for the selected
Ubuntu target. Ubuntu 26.04 is the default; 24.04 remains separately selectable.
Owner-approved package maintainer: `SmoothCast <gridout+sc@gmail.com>`. The builder refuses cross-distribution assembly.
The native installer contains the full frozen runtime, uses the system
package manager for dependencies, and embeds the source SHA and build target.
The job exercises actual APT installation, non-root headless checks, repair and
removal on a disposable Ubuntu runner, then uploads the .deb and SHA256 sidecar.

The recipient downloads and extracts the artifact, verifies the checksum, and
installs with `sudo apt install ./smoothcast_<version>_amd64.deb`. No Git or pip
on the recipient machine. Both Ubuntu targets require their own native evidence;
other architectures are not yet claimed.
This is an unsigned test artifact. It does not enrol an APT feed or auto-update;
signed, target-specific test-channel publication and one-time consent are
separate gates under #5167/#8400. Do not allow the source updater to overwrite
package-owned files, do not sign with an unapproved key, and do not promote
main or tag a release for this test workflow.

## Debian 13 amd64 test .deb (#8397)

The manually dispatched **Debian 13 test .deb** workflow mirrors the Ubuntu lane
inside a disposable `debian:13` container. Dispatch only from integrated
`develop`, pin the full SHA, and use the reviewed Debian 13 `Depends` default (`DEBIAN_13_DEPENDS` in `scripts/ci/build_debian_deb.py`, pending native linkage audit) and supply
the owner-approved maintainer. It verifies the SHA256 sidecar, `Source-Sha`,
`Build-Target: debian-13`, amd64, then runs install, headless checks, reinstall
and purge, and uploads `smoothcast-debian-13-amd64-test-<sha>` for 30 days.
In both lanes a second job, `link-worker`, installs that file as an ordinary
user would and runs the app's own isolation test (`scripts/ci/deb_link_worker.py`).
The tools for that worker are `Recommends` (`RECOMMENDS` in the same builder file).
The artifact is experimental and unsigned: no stable tag, main promotion, signing
key or feed enrolment. Native evidence from an actual dispatch is still required.
