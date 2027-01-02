# SmoothCast setup — fresh desktop to registered app

**No Python needs to be installed first.** Run the platform installer from a
downloaded SmoothCast source archive or checkout. It probes for Python 3.10+
and, if missing, acquires it using the OS package manager (Linux), verified
Homebrew (macOS), or WinGet / a verified Python installer (Windows).
Internet access and OS-native administrator approval may be necessary.

| Platform | Run | Default application folder | Runtime provider |
|---|---|---|---|
| Debian/Ubuntu/Fedora/Arch | `bash setup/linuxsetup.sh` | `~/.local/opt/smoothcast` | apt/dnf/pacman |
| macOS Intel/Apple Silicon | `bash setup/macsetup.sh` | `~/Applications/smoothcast` | Homebrew |
| Windows 10/11 x64 | Double-click `SmoothCast.bat` (setup and launch) or `setup/winsetup.bat` (interactive setup and launch) | `%LOCALAPPDATA%\Programs\smoothcast` | PowerShell + MSYS2 UCRT64 |

**Current runtime (9 December 2026):** the canonical `sc.py` starts or attaches to the windowless daemon and opens the browser. No GTK runtime or native-window fallback is required. Default application folder basename is exactly `smoothcast` on every platform; explicitly selected custom paths are preserved. Older GUI notes below are historical where inconsistent with the current launcher. See [platform evidence](../docs/PLATFORM_STATUS.md).

### Ubuntu/Debian: one terminal command

Run as your ordinary desktop user (not root). The only elevated commands
are native package-manager operations, which may request your password.
The official public repository supplies the bootstrap; no GitHub account is
needed. Download it completely over HTTPS before running it, rather than
piping a partially downloaded script into Bash:

```bash
(command -v curl >/dev/null || { sudo apt-get update && sudo apt-get install -y curl; }) && (f=$(mktemp) && trap 'rm -f -- "$f"' EXIT && curl --proto '=https' --tlsv1.2 -fsSL --connect-timeout 15 --max-time 120 https://raw.githubusercontent.com/gmanldn/smoothcast/develop/install.sh -o "$f" && bash "$f")
```

Review [the bootstrap source](../install.sh) before executing if desired.
This is the live official develop source-install route, not a signed stable
native package or a CI2-qualified release. It uses a private temporary
checkout, delegates to the canonical verified installer, installs into the
normal registered per-user location, cleans its temporary checkout, and opens
the WebUI. Only Python 3.10+ Ubuntu/Debian environments are supported.

Answer **y** at the automatic-update prompt to enable official develop
updates. The installer verifies that the systemd user timer is enabled and
active, then saves the explicit consent using the existing profile writer
before launching the application. Decline, EOF and unattended invocation
leave the existing choice unchanged. An existing main-channel profile is
never switched silently. The same explicit opt-in is available through
`python3 sc.py --install --yes --auto-updates` on a standard Linux install.

Check `systemctl --user is-active smoothcast-update.timer` and the Updates
section of Preferences. The timer stages and applies only through the
existing update integrity, ancestry, health and playback-safety checks;
it is not a promise of uninterrupted activation of every build. Standard
desktop operation does not enable an unattended boot service. The separate
persistent-node mode must satisfy its own update lifecycle contract (#3788).
Disable automatic updates in Preferences at any time. If timer or consent
verification fails, the installer reports it explicitly rather than claiming
success.

### Unified operator installer (owner #3841)

Once Python 3.10+ is available, run `python3 sc.py --install` (Windows:
`py -3 sc.py --install`). Interactive native setup scripts and a new ordinary
source-launch installation use this path. It prompts for a destination and
whether to rebuild the application runtime, preserving user settings and media.
It requires a fresh official develop archive, verifies its identity before
stopping owned processes, uses the transactional source installer and starts
the installed sc.py exactly once. Offline or unverifiable source refuses the
operation before stopping an existing service. A virgin destination without a
usable cleanup interpreter is prepared before cleanup, but never started until
cleanup succeeds. Run `python3 sc.py --clean` for an explicit reinstall and
restart: it uses the current verified official develop snapshot, stops recognised
owned primaries/helpers (including the old registered path), rebuilds the app
runtime, and requires the exact running SHA before reporting success. Clean
maintenance stops the verified user boot service and update timer, then
terminates recognised detached updater/setup workers before taking the
kernel installation locks. It does not wait behind a running boot supervisor
or delete lock files. The timer starts only after live-build verification. Existing
registered paths are retained; after uninstall the default is lowercase
`smoothcast`. User settings and media are preserved.

The WebUI launcher prints the selected node access URL and a verified or
not-verified result for http://smoothcast.local/. A successful local probe
does not prove a second client can resolve or reach it. Linux offers explicit
administrator-approved narrow port-80 helper provisioning; macOS and Windows
native provisioning/repair and persistent-node maintenance remain tracked
under #3841 and #3788. Do not claim complete platform parity or open WAN ports.
The existing registered boot service must be disabled before maintenance.

`--install-dir PATH` selects the destination, `--clean-runtime` explicitly
rebuilds the app-owned venv, and `--yes` selects default directory without
optional privilege or service prompts. `--check`, `--in-place` and ordinary
noninteractive bootstrap remain setup-only. A replaced clean runtime is
retained as a recovery backup; no profile or media is deleted.

### SmoothCast Companion question

On the first interactive launch of an installed copy, on every platform, the
launcher explains the optional SmoothCast Companion browser extension (it lets
the Live page show the title, artwork and length of a browser tab you cast) and
asks whether to set it up. Yes directs you to `/companion` in the WebUI to check
Chrome Web Store availability and pairing instructions. Until the listing is
approved, casting and manual identification remain available. The customer
offer does not unpack an extension or require Developer Mode. Developer/test
installation instructions are separately labelled in the guide. No is remembered.
Unattended installs are never asked
in the terminal; the WebUI asks once when first opened on the SmoothCast computer.

### Windows: first launch

After cloning and checking out `develop`, open the repository in File Explorer and double-click **SmoothCast.bat**. You do not need Python, MSYS2 or FFmpeg installed beforehand. Accept the suggested per-user install folder, or choose another writable location. The first run may take longer because native packages are provisioned. Once the app is installed, open **SmoothCast** from the Start Menu. Successful setup exits; a failed launch keeps the console open so its error message can be copied. To update a stale Windows install, close SmoothCast and run `setup\\winsetup.bat` from the updated checkout.

For receiver discovery, use the same trusted home network as the receiver. If Windows Firewall asks, permit access on private networks only; do not disable the firewall or enable public-network access.

**The installer prompts for an installation folder**, proposing the OS default
or the last successful destination. Press Enter to accept or type another
user-writable location. Noninteractive options:

- `--install-dir "<full path>"` — select where app files and .venv are installed;
  paths containing spaces work.
- `--yes` — accept the default/remembered location without prompting.
- `--check` — read-only check of an existing installation: no downloads,
  source copies, native package changes or shortcut updates.
- `--no-shortcuts` — install runtime without menu registration.
- `--link-tools` — optionally install yt-dlp and aria2c from native package
  repositories. With `--check`, probe these engines without installing them.
  This does not change the guest switches, which are on by default, or configure a sandbox.
- `--in-place` — explicitly install the existing checkout (developer mode);
  this is intentionally not the end-user default.

Rerunning setup repairs missing dependencies. Updates replace only app-managed
source files; a failed source copy, bootstrap or shortcut registration restores
their prior versions. User files and existing .venv are preserved. A failed
*new* installation is cleaned up. The copy rollback cannot reverse native OS
packages or in-place Python package changes already made to an existing .venv.
On macOS, the app bundle is assembled beside its registered path and replaced
only after its icon, launcher and metadata are complete; setup refuses to
replace a different or unrecognized `SmoothCast.app` bundle.

### Starting from a checkout when SmoothCast is already installed

`smoothcast`, `sc.py` and `SmoothCast.bat` in a checkout all use the same
launcher. It looks for an installed copy in this order: the folder the
installer remembered (its saved install location), then the OS default folder
from the table above if it holds a recognisable SmoothCast. When one is found
and it is not the checkout itself, the launcher hands off to the installed
`sc.py` (or `setup/launch.py` for installations that predate `sc.py`), keeping
your arguments and working directory, and prints
`SmoothCast: using installed application at <path>` to stderr. A hand-off is
marked so two launchers can never bounce between each other.

- **Already running:** relaunching `sc.py` (or a dock/menu entry) while
  SmoothCast is running presents the existing window and asks it to bounce its
  background services in place — the shared room, mesh, library indexer,
  heartbeat and MPRIS restart so a changed checkout or settings take effect.
  Playback is never interrupted: the active cast, session and tracker keep
  running. A launch from a different installation is still refused.

- **No installation found:** the first start runs setup (a normal copy to the
  per-user folder), then re-resolves the install location and launches the
  installed copy, not the checkout. If setup reports success but no usable
  runtime exists, the launcher stops and asks you to rerun the platform setup.
- **Updates:** before a GUI start, the launcher compares the installed copy with
  the checkout recorded as its source. It never downgrades a newer
  installation. A checkout that is behind its local `origin/develop` tracking
  ref, dirty, or on another branch is still usable: the launcher skips the
  automatic refresh and starts the installed build with a notice instead of
  refusing to launch. Pull `develop` and commit or stash changes, then restart
  to update. It makes no network request and no unsigned auto-pull. Windows and
  macOS need an explicit rerun of setup to install a changed build; Linux may
  refresh automatically only when no running SmoothCast would be disturbed.
- **`--portable`:** `smoothcast --portable [args]` explicitly runs from the
  checkout. It skips installed-copy discovery, uses or provisions the
  checkout's own `.venv` (in-place, without shortcuts) and never registers or
  overwrites desktop shortcuts, so it cannot repoint an installed app's dock
  entry at the checkout.
- **`--version`:** `smoothcast --version` (or `-V`) answers without starting the
  GUI and reports the *selected* source: the installed copy normally, the
  checkout with `--portable`. The stderr line above shows which one answered.
- **`--demo` and test runs** (`--self-test`, `SMOOTHCAST_TEST_CONTEXT=1`) are
  handled before any hand-off so they never touch a real installation.

### Fresh start: `sc.py --fresh`

`python3 sc.py --fresh` stops every SmoothCast window and helper owned by you
(identity-checked, TERM then KILL), removes stale stream files and the saved
session, then starts clean. Use it when casting stops responding. A plain
`sc.py` launch also replaces an instance that is running but no longer answers
its D-Bus activation (two 20 s probes), and keeps any live stream. Other users'
processes and the receivers themselves are never touched.

## Dependency inventory

| Layer | Required |
|---|---|
| Interpreter | Python 3.10+; venv/ensurepip |
| Media | FFmpeg 5+ with ffmpeg, ffprobe, ffplay; GStreamer is not required |
| Python runtime in .venv | `catt>=0.12,<0.14`, `PyChromecast>=13.1.0,<15`, `psutil>=5.9,<8`, `zeroconf>=0.132,<1`, `segno>=1.6,<2` and editable SmoothCast |
| Native installation | Linux apt/dnf/pacman; macOS Homebrew; Windows MSYS2 UCRT64 native Python, psutil, zeroconf and FFmpeg |
| Optional developers | pytest, ruff, mypy, PyInstaller and Pillow are not needed to launch |

Each script installs native dependencies, creates an isolated environment
(no GTK, PyGObject or `--system-site-packages` for new installs), verifies
the installed Python packages, then starts ffmpeg/ffprobe/ffplay
bounded `-version` probes to confirm they actually execute.

Application registration points at the installed location, never the source
archive: Linux XDG desktop/icon, a macOS `~/Applications/smoothcast.app`
with branded ICNS, and a Windows Start Menu link with branded ICO. The Windows shortcut targets the
installed `SmoothCast.bat`, which invokes canonical `sc.py` without relying on
Explorer inheriting MSYS2 environment variables. Setup reads the saved shortcut
back and fails if its target, arguments or working directory disagree.

## Optional guest media acquisition (#588)

On a host where you intend to permit link acquisition, run the normal
platform setup with `--link-tools`:

- Linux: `bash setup/linuxsetup.sh --link-tools`
- macOS: `bash setup/macsetup.sh --link-tools`
- Windows: `setup\winsetup.bat --link-tools`

The installer uses the native package manager (apt/dnf/pacman, Homebrew or
MSYS2 UCRT64). It checks both engines with bounded local version probes.
Rerunning with `--check --link-tools` is read-only. Missing or broken optional
engines cause an explicit failure when this option is requested.

Run `smoothcast --link-check --tools-only` (or `./sc.py` in a checkout)
to check the engines and FFprobe without requiring isolation.
`smoothcast --link-check` additionally reports whether an owner-configured
launcher exists. Neither command launches a GUI, contacts a receiver,
downloads a file or verifies isolation policy. Current YouTube extraction
may additionally require a compatible JavaScript runtime and a local EJS
package; consult the [upstream EJS requirements](https://github.com/yt-dlp/yt-dlp/wiki/EJS).

**Installation is not qualification.** Both guest switches are on by default, but
nothing downloads until an isolation launcher has passed its test. On Linux the
app sets up and tests its own; `SMOOTHCAST_LINK_SANDBOX` names another.
Do not use a pass-through launcher. Native sandbox provisioning and actual
authorised provider qualification remain open on #588.

## Platform caveats

- Very old Linux releases whose normal repositories only provide Python older
  than 3.10 are not supported. The installer stops instead of running it.
- A virgin Mac may need an Apple-managed Xcode Command Line Tools confirmation
  when Homebrew is installed. The reviewed Homebrew script has a pinned commit
  and checksum duplicated in `setup/bootstrap.py` and
  `setup/macsetup.sh`; update both together.
- On Windows, the initial Python is only the setup interpreter; the app's
  runtime comes from MSYS2 UCRT64 Python. A pinned fallback Python
  3.14.10 installer from python.org is verified by SHA-256 **and**
  Authenticode; no unverifiable download is executed.
- Windows/macOS native GUI, FFmpeg/codec and receiver paths still require
  actual machine qualification: see GitHub issue #209. Offline contract tests
  are not real-device certification.

## Security and portability

After Python acquisition, the Windows bootstrap downloads the latest official MSYS2 x64 installer from
the `msys2/msys2-installer` GitHub release and verifies its published SHA-256
sidecar *before running it*. When GitHub does not say which release is newest, for example
because of its request limit, setup uses the release and SHA-256 kept in
`setup/bootstrap.py` (`PINNED_MSYS2`). The official installer is invoked with its
documented unattended command-line switches; then pacman manages the UCRT64
packages. MSYS2 is installed under `C:\msys64` by default; set
`MSYS2_ROOT` for an existing installation in a different location. This
installs native binaries and may require administrator approval. A failed
download, mismatched hash or package-manager error stops setup.

On macOS, if `brew` is missing, setup downloads the upstream Homebrew
`install.sh` from a **pinned immutable Git commit**, rejects empty/oversize
downloads, compares a **reviewed SHA-256 digest**, and only then invokes Bash
on a private, temporary script in noninteractive mode. If download or integrity
validation fails, it never executes the installer. To upgrade this pinned
installer, review the new upstream source and update both
`HOMEBREW_INSTALL_COMMIT` and `HOMEBREW_INSTALL_SHA256` in
`setup/bootstrap.py`; rerun `tests/test_homebrew_verify.py` before release.
This verifies a reviewed artifact, not the trustworthiness of upstream code.

On Linux, `sudo` may request the user's password for native package
installation. No unverified shell-piped downloads or silently ignored
package-manager failures are permitted.

## Receiver route and media-port diagnostics

When a Chromecast is discovered but a cast cannot start or buffer, run the
explicit headless check from the installed environment:

```sh
smoothcast --network-check 192.168.1.41
```

Substitute the receiver's **private IPv4** address. The command prints JSON
with the OS-selected local source IPv4, the route's interface name (where
available), a bounded Chromecast TCP 8009 probe, possible VPN-interface
indicator, and loopback HTTP health for SmoothCast's HLS server. It also
provides `second_host_health_url`, for example
`http://192.168.1.25:8767/_smoothcast/health`. Open that exact URL from a
phone/second computer on the same LAN to verify the inbound TCP 8767 path.

**Interpretation matters:** a working local UDP route or HLS loopback check
cannot prove the receiver reaches this machine. An unreachable Cast control
port might mean the receiver is off, isolated by VPN/Wi-Fi, or filtered; the
command never labels one cause as proven. On Windows interface names may be
unavailable; the source IP is still reported. No diagnostic scan is run
automatically during launch, and no network I/O is done by routine tests.
The existing redacted support bundle intentionally omits private IPs; this
local command prints them solely for the person troubleshooting.

### In-window Cast connection check

The **Output device → Check connection** button runs the same private-LAN
route and TCP 8009/HLS checks for the **selected Google Cast receiver**.
It is opt-in and runs off the GTK thread; it does not send Play, Seek or
Stop, change the output target, or begin automatic background probing.
DLNA devices have different control protocols and are not checked by this
Cast-specific button.

The result is selectable text, including the exact media-port health URL
to open **from a second device while SmoothCast's HLS server is running**.
A healthy local check is not proof of receiver-to-PC reachability.
If a different receiver is selected before completion, the old result is
discarded. Do not export private receiver/local IPs in a support bundle.

## Clean installed wheel, outside the source checkout

Besides source-checkout setup, the CI artifact matrix checks packaging on
Linux, macOS and Windows. It builds an sdist, rebuilds a wheel **from that
sdist**, then installs it in a fresh, isolated venv from outside the checkout
with no `PYTHONPATH`. The headless checks assert that `smoothcast --version`,
`sc --version` and the GUI-script entry point resolve, that the installed
release version matches metadata, and that the HLS server helper and bundled
application icon are available. The icon is shipped as
`smoothcast_assets/local.cast-control.png` and is used by the GTK icon theme
when the app starts; it no longer requires adjacent `data/` from the Git
checkout. The original `data/cast-control.png` remains available to the
desktop shortcut installer.

CI builds only use development packaging tools; these are not extra
initial prerequisites for the normal setup scripts. They deliberately skip
installing the external Cast dependencies during wheel inspection, so the
headless artifact contract cannot establish real TV playback or native GTK
availability. Those require the platform setup process and device smoke tests.

Developers can rerun the isolated check after installing `build`, `wheel`,
and a current `setuptools`: `python3 scripts/ci/verify_installed_artifact.py`.
No graphical application is opened.

## Install-state database: route inventory (#821)

The per-install SQLite store (`src/install_store.py`, database
`install-state.sqlite3`) is created by `install_store.initialize()` under the
owning user's identity, never by a privileged installer process. This table
records what the code does **today**; it is an inventory, not acceptance.

| Route | Payload | Initialization boundary today | Install-time hook |
|---|---|---|---|
| Linux source setup (`setup/linuxsetup.sh`) | `.venv` plus checkout, host Python `sqlite3` | First application launch (off the GTK thread, `cast_control._initialize_install_store`) | `bootstrap.initialize_install_state` after setup succeeds (best effort, warns only) |
| macOS source setup (`setup/macsetup.sh`) | `.venv` plus checkout, Homebrew Python `sqlite3` | First application launch | `bootstrap.initialize_install_state` after setup succeeds (best effort, warns only) |
| Windows source setup (`setup/winsetup.bat`) | MSYS2 UCRT64 Python `sqlite3` | First application launch | `bootstrap.initialize_install_state` after setup succeeds (best effort, warns only) |
| Managed refresh / update (`setup/managed_activation.py`) | Release generation under `releases/` | Activation success records the build via `record_successful_activation` | existing activation journal; rollback must keep the restored build recorded |
| Frozen payload (`packaging/SmoothCast.spec`, DMG, MSI, Flatpak) | PyInstaller bundle with `sqlite3` and `_sqlite3` collected | First launch of the owning user (DMG drag-copy, Flatpak and machine-wide MSI cannot run user code at install) | none; first launch is the documented exception |

Open work, not yet done: pinned SQLite amalgamation with checksum and
statically linked binding, ELF/Mach-O/PE dependency inspection of each
artifact, install-time hooks for the source routes, and upgrade, repair,
rollback and uninstall fixtures. Until then the frozen payloads use the
stdlib `sqlite3` that PyInstaller collects, which is **UNVERIFIED** as
statically linked. Ordinary removal preserves the per-user state directory;
`smoothcast` activity clearing (`install_store.clear_activity`) is the existing
user-facing purge.

## What this does **not** establish yet

The dependency bootstrap, smoke checks and OS shortcut creation are automated,
but **Windows and macOS playback are not verified on real systems**. MSYS2
Python has different binary-wheel compatibility from CPython for some
dependencies, and Cast dependency installation may require additional packaging work.
Chromecast discovery/firewall permissions and native GTK window behaviour
also need testing. On Windows/macOS the encoder starts with software libx264;
the Linux VAAPI acceleration path is deliberately not attempted.

Do not call the Windows/macOS builds production-ready until the cross-platform
GUI, file dialogs, audio meter, FFmpeg encode, LAN discovery, cast controls,
sleep/resume and uninstall/reinstall have passed actual-machine smoke tests.

## Development validation

```bash
python3 -m unittest discover -s tests -p 'test_setup_bootstrap.py' -v
python3 -m unittest discover -s tests -p 'test_installer_locations.py' -v
python3 -m compileall -q setup src tests
ruff check setup tests
```

The `.github/workflows/verify.yml` setup-contract matrix runs those
portable checks on Ubuntu, macOS and Windows without installing GTK.

### Canonical launch

All source and installed application launches use root `sc.py` (Linux/macOS: `python3 sc.py`, Windows: `py -3 sc.py`). Native shortcuts are registered against the installed copy. The extensionless `smoothcast` script is only a compatibility alias. `setup/launch.py` is the internal runtime handoff, not a second public launcher. Installed wheel/frozen CLI commands retain their separate distribution entry points.
