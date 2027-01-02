# Flatpak packaging prototype — NOT a qualified release

Tracking: [#263](https://github.com/gmanldn/smoothcast/issues/263). This is
a **fail-closed build definition** to make Linux packaging work measurable; it
is **not** a published, verified Flatpak. The canonical current release path
remains PyInstaller (see [PACKAGING.md](PACKAGING.md)).

## Sandboxed behaviour

- Runtime/SDK: `org.freedesktop.Platform`/`Sdk` 26.08. There is no GTK, no
  GObject and no native window: the app is the headless web daemon plus the WebUI.
- Python: the `python3` module builds CPython 3.13 from the pinned python.org
  tarball (sha256) into `/app`; `python3-deps.json` then installs hash-pinned wheels
  (`dbus-fast` for MPRIS, plus catt/pychromecast/zeroconf/psutil/segno).
- Network: enabled for LAN discovery, Cast/DLNA and the room web portal.
- No display, audio or home access: the browser is reached through the host's
  OpenURI portal (`xdg-open`); if it is missing the launcher sets
  `SMOOTHCAST_NO_BROWSER` and prints the URL. DRI stays for VAAPI encoding.
- Media: **read-only** `xdg-music` and `xdg-videos`; everything else arrives through
  WebUI uploads. Application data and transcode output are sandbox-private.
- D-Bus: owns `org.mpris.MediaPlayer2.smoothcast` on the session bus only.
- Temporary files: `TMPDIR` is `/var/tmp`, which is `cache/tmp` in the app's own data
  folder, because a second sandbox cannot share `/tmp`. Each run has one folder there,
  `smoothcast-run-*`, and the next start removes those that no running copy uses.
- YouTube: `scripts/link_sandbox_flatpak.py` runs yt-dlp in a second sandbox with no
  network, bus or user files. Magnets are not offered.
- Ports: the room's preferred port 666 is privileged and cannot be bound inside the
  sandbox (no finish-arg grants it); the daemon falls back to 8080/an ephemeral port
  and publishes the actual URL. mDNS and the mesh UDP beacon use `--share=network`
  sockets from Python (`zeroconf`), so Avahi is not required.
- No host filesystem write, host command execution, system D-Bus access or
  unrestricted devices are granted. Do not use `flatpak-spawn --host` to
  bypass packaging missing dependencies.

## Build inputs (all pinned, all offline inside the sandbox)

- **Python dependencies:** `packaging/flatpak/python3-deps.json` lists every
  runtime wheel (plus the setuptools/wheel build backend) by URL and sha256 for
  the manifest's CPython 3.13 on x86_64; `requirements.lock.txt` is the same set in
  readable form. Regenerate both with
  `python3 packaging/flatpak/lock_python_deps.py` after changing
  `[project].dependencies` (pip `--dry-run` resolution; nothing executes).
- **FFmpeg:** the runtime ships libraries, not the `ffmpeg` and `ffprobe`
  executables SmoothCast runs (`ffplay` is not built: no display), so the manifest builds
  x264 (pinned `stable` commit) and FFmpeg `n8.1.3` (pinned commit) with
  `--enable-gpl --enable-libx264 --enable-vaapi`: libx264 is the universal
  fallback encoder and VAAPI the primary Linux path. The result is GPL.
- The app module fails the build if the Python dependencies or `sc_core_daemon`
  do not import from `/app`, or if an FFmpeg tool or encoder is missing.
- Launcher: `smoothcast-flatpak` execs `smoothcast`, which starts or attaches to the
  daemon and opens the WebUI once (single-tab marker, `browser_single_open`).

## Building

CI builds it: `.github/workflows/flatpak.yml` runs on every develop push that
touches `packaging/flatpak/**` (marked experimental, so a red build does not
fail the develop head). It downloads sources first, builds with `--disable-download`,
caches `.flatpak-builder`, and uploads `SmoothCast.flatpak` on success and the logs always. Locally, on a machine with `flatpak-builder`:

```sh
flatpak install --user flathub org.freedesktop.Platform//26.08 org.freedesktop.Sdk//26.08
flatpak-builder --user --install --force-clean build \
  packaging/flatpak/io.github.gmanldn.SmoothCast.json
flatpak run --command=smoothcast io.github.gmanldn.SmoothCast --version
```

The launcher entry and icon are exported as
`io.github.gmanldn.SmoothCast.desktop` and `io.github.gmanldn.SmoothCast.png`.

## Qualification before closing #263

1. Create an auditable offline dependency/FFmpeg bundle with pinned sources,
   hashes, licences, ABI and runtime imports. Confirm a clean Flatpak build
   succeeds without using the network inside the sandbox.
2. On **Debian and Fedora**, install the built bundle into a fresh user profile;
   verify the launcher, icon, source-file picker, local preview and cleanup.
3. Verify LAN discovery (mDNS/SSDP where permitted), FFmpeg HLS playback,
   receiver control and room portal against a fake receiver first; real
   hardware results belong in #208.
4. Verify app restart, per-user config persistence and isolation, log output,
   denial of host writes, and uninstall without touching personal media.
5. Attach the exact source SHA, runtime version, Flatpak Builder logs and
   distribution versions to #263, then consider the ticket for closure.

Quick syntax/security structure test (not a build test):

```sh
python3 -m unittest discover -s tests -p test_flatpak_manifest.py
```

Do **not** advertise this as a one-click install until the above qualification
is complete.
