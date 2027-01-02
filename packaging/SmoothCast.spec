"""Canonical native PyInstaller onedir build; invoked by scripts/build_release.py.

Do not use --onefile: local media helpers and startup latency make an explicit
folder (or macOS .app bundle) the safer release format.
Build separately on each OS with a supported native CPython interpreter.
"""
import sys
from pathlib import Path

from importlib.metadata import requires, version
from runpy import run_path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).resolve().parent
ICON_ROOT = ROOT / "build" / "pyinstaller" / "icons"
ICON = ICON_ROOT / ("SmoothCast.ico" if sys.platform == "win32" else "SmoothCast.icns")
if sys.platform in {"win32", "darwin"} and not ICON.is_file():
    raise FileNotFoundError(f"Build icon missing: {ICON}; use scripts/build_release.py")

BUILD_COMMIT = ROOT / "build" / "pyinstaller" / "build_commit.txt"
if not BUILD_COMMIT.is_file():
    raise FileNotFoundError(f"Build commit missing: {BUILD_COMMIT}; use scripts/build_release.py")

# The isolated link worker runs on the system Python: plain files, apart from the
# bundle's modules, laid out as the launchers expect (src/link_provision.py). Linux only.
SANDBOX = [
    (str(ROOT / folder / name), "sandbox/" + folder)
    for folder, name in (("scripts", "link_sandbox_bwrap.py"), ("scripts", "link_sandbox_peer.py"),
                         ("scripts", "link_isolation_test.py"),
                         ("src", "link_egress.py"), ("src", "task_runtime.py"))
] if sys.platform.startswith("linux") else []

catt_datas, catt_binaries, catt_modules = collect_all("catt")
ytdlp_datas, ytdlp_binaries, ytdlp_modules = collect_all("yt_dlp")

# The isolated link worker starts yt-dlp as a program of its own (src/link_acquisition.py). It has a
# small archive of its own, so it starts fast.
YTDLP = []
if sys.platform.startswith(("linux", "win32", "darwin")):
    from packaging.requirements import Requirement

    solver_pin = next(Requirement(line) for line in requires("yt-dlp") if line.startswith("yt-dlp-ejs"))
    if not solver_pin.specifier.contains(version("yt-dlp-ejs")):
        raise RuntimeError(f"yt-dlp {version('yt-dlp')} ignores any solver but {solver_pin}")
    ytdlp = Analysis(
        [str(ROOT / "packaging" / "ytdlp_entry.py")],
        datas=[*collect_data_files("yt_dlp_ejs"), *copy_metadata("yt-dlp"), *copy_metadata("yt-dlp-ejs")],
        hiddenimports=ytdlp_modules + collect_submodules("yt_dlp_ejs"),
        # Nothing here writes tags, draws or casts.
        excludes=["gi", "mutagen", "PIL", "psutil", "catt", "pychromecast", "tkinter"],
        noarchive=False,
    )
    ytdlp_exe = EXE(
        PYZ(ytdlp.pure), ytdlp.scripts, [], exclude_binaries=True, name="yt-dlp",
        console=True, strip=False, upx=False,
    )
    if Path(ytdlp_exe.name).stat().st_size > 15 << 20:
        raise RuntimeError("yt-dlp is too large for the isolation check (src/link_sandbox_probe.py)")
    YTDLP = [ytdlp_exe, ytdlp.binaries, ytdlp.datas]

# Windows and macOS have no system Python to run a launcher, nor a JavaScript program for yt-dlp (#10727, #10800).
if sys.platform in {"win32", "darwin"}:
    qjs, launcher = ("qjs.exe", "windows") if sys.platform == "win32" else ("qjs", "macos")
    sandbox = Analysis(
        [str(ROOT / "scripts" / f"link_sandbox_{launcher}.py")],
        pathex=[str(ROOT / "src"), str(ROOT / "scripts")],
        excludes=["gi", "PIL", "psutil", "catt", "pychromecast", "tkinter", "yt_dlp"],
        noarchive=False,
    )
    YTDLP += [
        EXE(PYZ(sandbox.pure), sandbox.scripts, [], exclude_binaries=True, name="link-sandbox",
            console=True, strip=False, upx=False),
        sandbox.binaries, sandbox.datas,
        [(qjs, str(ROOT / "build" / "quickjs" / qjs), "EXECUTABLE"),
         ("legal/QuickJS-LICENSE.txt", str(ROOT / "build" / "quickjs" / "LICENSE"), "DATA")],
    ]

# The macOS app's own FFmpeg (#10800), made by scripts/packaging/build_macos_ffmpeg.py. Programs go
# beside the app's own in Contents/MacOS, where only programs may be; their licences go to Resources.
FFMPEG, FFMPEG_LEGAL = [], []
if sys.platform == "darwin":
    made = ROOT / "build" / "macos-ffmpeg"
    FFMPEG = [(name, str(made / name), "EXECUTABLE") for name in ("ffmpeg", "ffprobe")]
    FFMPEG_LEGAL = [(str(made / "licences" / "*"), "legal/ffmpeg")]
    if not all(Path(path).is_file() for _name, path, _kind in FFMPEG):
        raise FileNotFoundError(f"FFmpeg missing in {made}; use scripts/packaging/build_macos_ffmpeg.py")

a = Analysis(
    [str(ROOT / "src" / "frozen_entry.py")],
    pathex=[str(ROOT / "src")],
    binaries=[*catt_binaries, *ytdlp_binaries],
    datas=[
        (str(ROOT / "LICENSE"), "legal"),
        (str(ROOT / "packaging" / "SmoothCast-NOTICE.txt"), "legal"),
        (str(ROOT / "src" / "smoothcast_assets" / "OpenCC-LICENSE.txt"), "legal"),
        (str(ROOT / "src" / "smoothcast_assets" / "local.cast-control.png"), "smoothcast_assets"),
        (str(ROOT / "data" / "cast-control.png"), "data"),
        (str(BUILD_COMMIT), "."),
        *SANDBOX,
        *FFMPEG_LEGAL,
        *catt_datas,
        *ytdlp_datas,
    ],
    hiddenimports=[
        *catt_modules,
        *ytdlp_modules,
        *collect_submodules("pychromecast"),
        # MPRIS uses lazy D-Bus imports and is supported on Linux only.
        *(collect_submodules("dbus_fast") if sys.platform == "linux" else []),
        "portal",
        # Loaded by name at run time, so PyInstaller cannot see them. Without
        # subtitle_upload no packaged build can start a cast.
        "portal_cover_route", "subtitle_cues", "subtitle_upload",
        # The install-state store uses stdlib sqlite3. Keep its native module
        # in every frozen OS payload instead of relying on host Python.
        "sqlite3",
        "_sqlite3",
    ],
    hookspath=[],
    excludes=["gi"],
    noarchive=False,
)
pyz = PYZ(a.pure)

# A GUI entry never flashes a Windows console. The console companion is also
# shipped for support/CI, so --version and --diagnostics produce visible output.
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name="SmoothCast",
    console=sys.platform not in {"win32", "darwin"},
    icon=str(ICON) if sys.platform in {"win32", "darwin"} else None,
    strip=False, upx=False,
)
console_exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name="SmoothCastCLI",
    console=True,
    icon=str(ICON) if sys.platform in {"win32", "darwin"} else None,
    strip=False, upx=False,
)
bundle = COLLECT(
    exe, console_exe, a.binaries, a.datas, *YTDLP, FFMPEG,
    strip=False, upx=False, name="SmoothCast",
)
if sys.platform == "darwin":
    app = BUNDLE(
        bundle, name="SmoothCast.app",
        icon=str(ICON),
        bundle_identifier="local.smoothcast.player",
        version=run_path(str(ROOT / "src" / "version.py"))["__version__"],
        info_plist={"CFBundleName": "SmoothCast", "CFBundleDisplayName": "SmoothCast",
                    # The release is built on macOS 15, and its Python accepts nothing older.
                    "LSMinimumSystemVersion": "15.0"},
    )
