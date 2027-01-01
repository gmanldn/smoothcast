"""Canonical native PyInstaller onedir build; invoked by scripts/build_release.py.

Do not use --onefile: local media helpers and startup latency make an explicit
folder (or macOS .app bundle) the safer release format.
Build separately on each OS with a supported native CPython interpreter.
"""
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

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
    exe, console_exe, a.binaries, a.datas,
    strip=False, upx=False, name="SmoothCast",
)
if sys.platform == "darwin":
    app = BUNDLE(
        bundle, name="SmoothCast.app",
        icon=str(ICON),
        bundle_identifier="local.smoothcast.player",
        info_plist={"CFBundleName": "SmoothCast", "CFBundleDisplayName": "SmoothCast"},
    )
