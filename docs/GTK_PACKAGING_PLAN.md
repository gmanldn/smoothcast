# GTK packaging plan (#2007, prep for GTK_DELETION_MANIFEST.md PR 9a/9b/9c)

What each packaging file changes when GTK is deleted, and what each platform needs instead
for the web-first daemon (`sc_core_daemon`, one web UI). Nothing here is applied yet: it is
the checklist for the packaging PRs that follow the code deletion (manifest section E, PR 9).
`tests/test_gtk_packaging_plan.py` keeps it true: every file named exists, every anchor in
the Anchor column is still a literal string (or JSON key) in that file, and every packaging
file that still mentions GTK, MSYS2 or PyGObject is named here. Anchors are strings, not line
numbers, so unrelated merges cannot turn the ratchet red.

**UNVERIFIED everywhere below that needs a native build.** This host is Linux with no
PyInstaller run, no Flatpak build, no MSI, no macOS and no Windows. The headless suite proves
only that the daemon imports and starts without `gi` (`tests/test_frozen_daemon_entry.py`,
`tests/test_headless_gi_static_ratchet.py`). Every "instead" cell is a design, not a result.

Row format: `| file | anchors (verified) | change when GTK goes | web-first replacement |`.
An anchor `json:a.b=value` is a key path in a JSON file.

## 1. Frozen entry and CLI (all platforms)

| File | Anchors | Change when GTK goes | Instead |
|---|---|---|---|
| `src/cli.py` | `--_smoothcast-package-check`, `sc_core_daemon` | DONE at the cutover: the package check imports `sc_core_daemon` instead of `gi`, `Gtk`, `Adw`, and `--core` starts the daemon; there is no `cast_control` fall-through | keep the flag and its output (icon SHA-256) because `verify_frozen_artifact.py`, `smoke_windows_msi.py`, `smoke_wine_msi.py` and `package.yml` call it; drop the `gi` imports and import `sc_core_daemon` instead. A bare launch in a bundle must start the daemon and open the browser: a bundle has no `setup/launch.py`, so `--core` (added by #3411) is the child command; `daemon_default.run` still builds `[python, src/sc_core_daemon.py]`, which cannot work when `sys.executable` is the bundle, so use `[sys.executable, "--core"]` when `sys.frozen` |
| `src/frozen_entry.py` | `from cli import main` | none | stays: freeze support first, then `cli.main` |
| `sc.py` | `windowless SmoothCast service` | DONE at the cutover: the docstring now says the launcher starts the windowless service and opens the web UI; it delegates to `setup/launch.py` | none |
| `pyproject.toml` | `[project.gui-scripts]`, `smoothcast-gui = "cli:main"`, `dbus-fast>=2,<6; sys_platform == 'linux'`, `PyGObject>=3.46` | delete the `gtk` extra (`PyGObject>=3.46`) and reword `description` | `dbus-fast` is already a core Linux dependency and the `mpris` extra; `smoothcast-gui` stays so Windows gets a console-less launcher |

## 2. PyInstaller (Linux, macOS, Windows frozen builds)

| File | Anchors | Change when GTK goes | Instead |
|---|---|---|---|
| `packaging/SmoothCast.spec` | `excludes=["gi", "gi_lazy"]`, `collect_submodules("dbus_fast")`, `frozen_entry.py` | DONE in source: no explicit GI or legacy desktop imports, exclude GI and the old lazy adapter | Linux-only D-Bus collection, native SQLite and the daemon entry remain; native frozen artifact verification UNVERIFIED |
| `scripts/build_release.py` | `def check_environment()`, `from ci.verify_frozen_artifact import verify` | DONE in source: removed desktop dependency preflight and macOS HarfBuzz replacement | Native CPython with packaging dependencies; keep artifact verification on all platforms |
| `scripts/ci/fix_macos_pillow_harfbuzz.py` | `GTK-compatible HarfBuzz` | delete the module and `tests/test_macos_pillow_harfbuzz.py` | nothing |
| `scripts/ci/verify_installed_artifact.py` | `assert "gi" not in sys.modules`, `import GTK` | the assertion already enforces the GTK-free target and stays; reword the comments | keep as the installed-artifact gate |
| `scripts/ci/windows_payload.py` | `BUILD_ROOT_MARKERS`, `"msys64"`, `"\\ucrt64\\"` | markers stay while the build runs from MSYS2; the DLL allow-list shrinks when the GTK DLLs leave | re-derive the expected DLL set from a native build (UNVERIFIED) |
| `scripts/ci/smoke_windows_msi.py` | `No inherited Python, MSYS2, GTK, GI, GStreamer or FFmpeg developer paths`, `--_smoothcast-package-check` | comment only, plus the package-check semantics above | add a smoke that runs `SmoothCastCLI.exe --core` and reads the endpoint file (UNVERIFIED, needs Windows) |

## 3. Linux

| File | Anchors | Change when GTK goes | Instead |
|---|---|---|---|
| `packaging/flatpak/io.github.gmanldn.SmoothCast.json` | `json:runtime=org.gnome.Platform`, `json:runtime-version=51`, `json:sdk=org.gnome.Sdk`, `json:command=smoothcast`, `--socket=wayland`, `--socket=fallback-x11`, `--device=dri`, `sc_core_daemon`, `python3-deps.json` | DONE (#3128): the build smoke imports `sc_core_daemon` instead of `gi`/`Gtk`/`Adw`; `org.gnome.Platform` is chosen for GTK; the display sockets exist for the GTK window | KEEP `--device=dri`: it is what lets `ffmpeg -encoders` show `h264_vaapi` (the manifest smoke checks it). KEEP `--socket=wayland`/`fallback-x11`/`pulseaudio` only while `src/local_playback.py` opens an `ffplay` window; drop them if that feature is cut. MPRIS needs `--own-name=org.mpris.MediaPlayer2.smoothcast` (`mpris_service.BUS_NAME`) in `finish-args` (UNVERIFIED: Flatpak's name policy). A runtime change to `org.freedesktop.Platform` needs a CPython module in the manifest, so it is an owner decision, not a mechanical edit |
| `packaging/flatpak/python3-deps.json` | `json:name=python3-deps` | regenerate with `lock_python_deps.py` | it has no `dbus-fast` today although `pyproject.toml` lists it for Linux; the regenerated lock must include it (and its wheel hashes) |
| `packaging/flatpak/io.github.gmanldn.SmoothCast.desktop` | `StartupWMClass=local.cast-control`, `StartupNotify=true`, `Exec=smoothcast` | no window will carry that WM class, and a launcher that starts a browser tab never ends startup notification | drop `StartupWMClass`; `StartupNotify=false` (same decision as #3389 for the host desktop entry) |
| `.github/workflows/package.yml` | `Install GTK4/libadwaita, Python GI and media prerequisites`, `python3-gi python3-venv gir1.2-gtk-4.0`, `--system-site-packages .packaging-venv`, `libgtk-4-media-gstreamer` | the apt line and the `--system-site-packages` venv exist only to reach the distro PyGObject | `apt-get install -y python3-venv ffmpeg`, a plain venv |
| `.github/workflows/flatpak.yml` | `packaging/flatpak/**` | none beyond the manifest smoke it already builds | unchanged |
| `setup/bootstrap.py` | `GUI_CHECK`, `LINUX_PACKAGES`, `LINUX_CORE_PACKAGES`, `libgtk-4-media-gstreamer`, `def gtk_required`, `SMOOTHCAST_REQUIRE_GTK`, `GI_TYPELIB_PATH` | `LINUX_PACKAGES` and the `gtk_required()` branches, `gui_ok`, `linux_media_ready`, the GTK clauses of `ensure_venv` and the `--system-site-packages` fallback | `LINUX_CORE_PACKAGES` is already the GTK-free list and becomes the only one; the daemon needs no system Python bindings |

## 4. macOS

| File | Anchors | Change when GTK goes | Instead |
|---|---|---|---|
| `.github/workflows/package.yml` | `Install Homebrew's matching native Python and GTK runtime`, `brew install python pygobject3 gtk4 libadwaita gstreamer gst-plugins-good ffmpeg` | the formula list and `--system-site-packages` | `brew install python ffmpeg`; a plain venv. UNVERIFIED (needs a macOS runner) |
| `setup/bootstrap.py` | `_MACOS_CORE`, `_MACOS_GTK`, `pygobject3` | `_MACOS_GTK`, `macos_packages` GTK branch and the `install_macos` GTK check | `_MACOS_CORE = ("python", "ffmpeg")` |
| `setup/macsetup.sh` | `Homebrew installer` | none (it only acquires Python) | unchanged |
| `setup/launch.py` | `SMOOTHCAST_NATIVE_PREFIX`, `prefix / "bin"` | DONE (#3128): the `GI_TYPELIB_PATH`/`PYGI_DLL_PATH` exports and the `GUI_CHECK` runtime clause are removed | KEEP the Homebrew `bin`/`sbin` PATH prefix: the source-install daemon finds `ffmpeg` and `ffprobe` through it, and a Finder-launched app otherwise has only `/usr/bin:/bin`. When `native_runtime` goes, derive the prefix from `brew --prefix` or the two standard prefixes (`_runtime_environment_for` already falls back to them). Leased by #3374 and the launcher PRs: do not edit from this plan's PR |
| `setup/shortcuts.py` | `local.smoothcast.player`, `CFBundleExecutable`, `app_launcher` | none | the `.app` is a shell script that runs `sc.py --web`; the bundle gains no window, so the Dock icon of the spawned daemon needs an owner decision (`LSUIElement`/`LSBackgroundOnly`), UNVERIFIED |
| `packaging/SmoothCast.spec` | `bundle_identifier="local.smoothcast.player"` | add the Info.plist key chosen above | `info_plist` is the place (UNVERIFIED) |

There is no launchd, login item or autostart code in the repository on any platform, so
nothing to remove; "start at login" would be a new feature, not part of this migration.
The runtime socket is `/tmp/smoothcast-<uid>/smoothcast/core.sock` on a Mac (no
`XDG_RUNTIME_DIR`); relocating it under `$TMPDIR` (`/var/folders/...`) is an owner decision
because the launcher and the daemon would have to derive the same path from different
environments, which cannot be verified here.

## 5. Windows

| File | Anchors | Change when GTK goes | Instead |
|---|---|---|---|
| `.github/workflows/package.yml` | `mingw-w64-ucrt-x86_64-python-gobject`, `mingw-w64-ucrt-x86_64-gtk4`, `mingw-w64-ucrt-x86_64-libadwaita`, `mingw-w64-ucrt-x86_64-gstreamer`, `msystem: UCRT64`, `--_smoothcast-package-check` | four packages leave the `install:` list | keep `python pip psutil pillow zeroconf pyinstaller yt-dlp ffmpeg`. Whether to also leave MSYS2 for python.org CPython (different wheels for Pillow, zeroconf, psutil and PyInstaller bootloader) is an owner decision and a separate native-verified PR (UNVERIFIED) |
| `scripts/build_windows_msi.py` | `MSYS2 UCRT64 Python that can import GTK4`, `a 64-bit (UCRT64) Python is required` | the docstring and the UCRT64 prerequisite if MSYS2 is left | accept any 64-bit CPython that imports PyInstaller |
| `packaging/windows/Product.wxs` | `GTK4 runtime enforces Windows 10 in practice` | one comment: the Windows floor then follows the Python and PyInstaller floor | no payload change in the authoring; the payload is the PyInstaller folder |
| `setup/bootstrap.py` | `WINDOWS_PACKAGES`, `_WINDOWS_GTK_PREFIXES`, `mingw-w64-ucrt-x86_64-gtk4`, `download_verified_msys2`, `PYGI_DLL_PATH`, `MAX_MSYS2_DOWNLOAD_BYTES` | GTK entries of `WINDOWS_PACKAGES`, `windows_env` typelib/DLL variables; if MSYS2 is dropped, `msys2_root`, `download_verified_msys2`, `install_windows` | `setup/windows_python.ps1` already installs a verified python.org interpreter for the bootstrap itself; a source install could use it for the venv (owner decision, UNVERIFIED) |
| `setup/native_runtime.py` | `Persist the native GTK runtime`, `.smoothcast-native-runtime.json` | the module records which GTK-capable Python/prefix setup selected; leased by #3111 | delete with its callers `setup/bootstrap.py` and `setup/launch.py`, `tests/test_native_runtime_manifest.py`; keep the Homebrew PATH rule above |
| `SmoothCast.bat` | `windows_python.ps1`, `-Launch` | none | passes `--web` already |

## 6. Updater, probes and docs (all platforms)

| File | Anchors | Change when GTK goes | Instead |
|---|---|---|---|
| `setup/managed_probe.py` | `APP_ENTRY = "src/cast_control.py"`, `DAEMON_ENTRY`, `SMOOTHCAST_REQUIRE_GTK` | `APP_ENTRY` and the GTK probe clause | `ENTRIES = (DAEMON_ENTRY,)` |
| `setup/auto_update.py` | `org.gtk.Actions.Activate`, `A GTK primary is addressed over D-Bus` | `request_primary_quit` keeps `gdbus` only for a GTK pid | address the daemon by verified-pid SIGTERM (macOS and Linux) and `pid_alive`-guarded termination on Windows (#3354's `ipc_platform`) |
| `setup/restart_scope.py` | `GTK-free, network-free` | comment | unchanged |
| `setup/daemon_default.py` | `GTK-free and import-light` | comment; `DEFAULT_MODE` flips to `daemon` in the cutover PR | frozen command, see section 1 |
| `setup/web_first.py` | `instead of a GTK window` | comment | unchanged |
| `setup/managed_activation.py` | `Python/GTK installation` | comment | reword |
| `setup/managed_archive.py` | `subprocess, GTK, pip` | comment | reword |
| `setup/managed_generations.py` | `subprocess, GTK, pip` | comment | reword |
| `setup/managed_source.py` | `never runs pip/GTK` | comment | reword |
| `setup/README.md` | `GStreamer is not required`, `MSYS2 UCRT64 native Python, psutil, zeroconf and FFmpeg` | DONE (#3128): the GUI row is gone and the table lists the web-only prerequisites; originally the GTK4/libadwaita/PyGObject prerequisite table | Python 3.10+, FFmpeg, a browser; guarded by `tests/test_setup_readme_install_state.py` |

## 7. CI workflows named by the manifest (section C2), not repeated here

`.github/workflows/verify.yml`, `develop-regressions.yml`, `portal-security.yml` and
`qualify-test.yml` are GTK CI, not packaging; their exact edits are in
`GTK_DELETION_MANIFEST.md` section C2 and `scripts/ci/*` rows in C1.

## Order and gates

1. Code deletion (manifest PR 6/7) first; this plan applies after it (manifest PR 9).
2. Linux first (9a): only package lists and Flatpak, verifiable by the Flatpak CI job.
3. macOS (9b) and Windows (9c) each need a native build, MSI smoke and a clean-machine launch
   before merging: the headless suite cannot prove them.
