"""Build the FFmpeg inside the macOS app from pinned source archives (#10800).

    python scripts/packaging/build_macos_ffmpeg.py --out build/macos-ffmpeg

``packaging/macos-ffmpeg.lock.json`` names every source with its size and SHA-256 (x264 publishes
no archives, so its Git commit is the pin). Anything else is refused before it is unpacked. The
result uses only libraries that macOS itself has. Beside the programs it leaves every licence text
and, for the release page, one archive with all the sources, this script and the lock.

Needs Apple's command line tools and, to build only: nasm, meson, ninja, pkgconf, autoconf,
automake and libtool.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
LOCK_FILE = ROOT / "packaging" / "macos-ffmpeg.lock.json"
TOOLS = ("ffmpeg", "ffprobe")
SOURCE_ARCHIVE = "smoothcast-macos-ffmpeg-source.tar.gz"
MESON = ["--libdir=lib", "--default-library=static", "--buildtype=release", "--auto-features=disabled"]
AUTOCONF = ["--enable-static", "--disable-shared"]
# Libraries in the order they need each other; FFmpeg itself comes last.
RECIPES: dict[str, list[str]] = {
    "x264": ["configure", "--enable-static", "--enable-pic", "--disable-cli", "--disable-opencl"],
    "dav1d": ["meson", "-Denable_tools=false", "-Denable_tests=false"],
    "lame": ["configure", *AUTOCONF, "--disable-frontend", "--disable-decoder"],
    "opus": ["configure", *AUTOCONF, "--disable-doc", "--disable-extra-programs"],
    "freetype": ["configure", *AUTOCONF, "--with-harfbuzz=no", "--with-brotli=no", "--with-png=no",
                 "--with-bzip2=no", "--with-zlib=no"],
    "fribidi": ["meson", "-Ddocs=false", "-Dbin=false", "-Dtests=false"],
    "harfbuzz": ["meson", "-Dfreetype=enabled", "-Dcoretext=disabled", "-Dtests=disabled", "-Ddocs=disabled",
                 "-Dutilities=disabled"],
    "libass": ["configure", *AUTOCONF, "--disable-fontconfig", "--disable-libunibreak"],
    "zimg": ["autogen", *AUTOCONF],
}


class BuildError(RuntimeError):
    pass


def load_lock(path: Path = LOCK_FILE) -> dict:
    lock = json.loads(path.read_text(encoding="utf-8"))
    if list(lock["sources"]) != [*RECIPES, "ffmpeg"]:
        raise BuildError("the lock and the recipes name different sources")
    for name, source in lock["sources"].items():
        pinned = (re.fullmatch(r"[0-9a-f]{40}", source["version"]) if "git" in source
                  else re.fullmatch(r"[0-9a-f]{64}", source["sha256"]) and source["size"] > 0)
        if not pinned or not str(source.get("git") or source["url"]).startswith("https://") or not source["texts"]:
            raise BuildError(f"{name} is not pinned")
    return lock


def fetch(name: str, source: dict, folder: Path, *, opener=urllib.request.urlopen, sleep=time.sleep) -> Path:
    """Download one archive and return it only if it is exactly the pinned one."""
    target = folder / f"{name}-{source['version']}{re.search(r'[.]tar[.][a-z0-9]+$', source['url'])[0]}"
    problem: Exception | None = None
    for attempt in range(3):
        if attempt:
            sleep(5 * attempt)
        try:
            with opener(urllib.request.Request(source["url"], headers={"User-Agent": "packaging-build"}), timeout=60) as reply:
                data = reply.read(source["size"] + 1)
            if len(data) != source["size"] or hashlib.sha256(data).hexdigest() != source["sha256"]:
                raise BuildError("it is not the pinned archive")
            target.write_bytes(data)
            return target
        except (OSError, BuildError) as exc:
            problem = exc
    raise BuildError(f"cannot use {source['url']}: {problem}")


def fetch_git(name: str, source: dict, folder: Path) -> Path:
    """The same for a Git commit, whose name is the checksum of its content."""
    commit = source["version"]
    with tempfile.TemporaryDirectory(prefix="sc-git-") as temp:
        git = ["git", "-C", temp, "-c", "core.autocrlf=false"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "fetch", "-q", "--depth", "1", source["git"], commit], check=True, timeout=300)
        found = subprocess.run([*git, "rev-parse", "FETCH_HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        if found != commit:
            raise BuildError(f"{name} answered with another commit")
        subprocess.run([*git, "fsck", "--strict", "--no-dangling"], check=True, stdout=subprocess.DEVNULL, timeout=300)
        target = folder / f"{name}-{commit}.tar.gz"
        subprocess.run([*git, "archive", f"--prefix={name}-{commit}/", "-o", str(target), commit], check=True)
    return target


def unpack(archive: Path, folder: Path) -> Path:
    with tarfile.open(archive) as files:
        files.extractall(folder, filter="data")
    only, = folder.iterdir()
    return only


def step(name: str, command: list[str], cwd: Path, env: dict[str, str]) -> None:
    began = time.monotonic()
    done = subprocess.run(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors="replace", timeout=1800, check=False)
    if done.returncode:
        raise BuildError(f"{name}: {' '.join(command[:2])} failed\n{done.stdout[-4000:]}")
    print(f"{name}: {command[0]} {time.monotonic() - began:.0f} s", flush=True)


def build_library(name: str, tree: Path, prefix: Path, env: dict[str, str]) -> None:
    kind, *options = RECIPES[name]
    jobs = f"-j{os.cpu_count() or 2}"
    if kind == "meson":
        step(name, ["meson", "setup", "b", f"--prefix={prefix}", *MESON, *options], tree, env)
        step(name, ["meson", "install", "-C", "b"], tree, env)
        return
    if kind == "autogen":
        step(name, ["./autogen.sh"], tree, env)
    step(name, ["./configure", f"--prefix={prefix}", *options], tree, env)
    step(name, ["make", jobs], tree, env)
    step(name, ["make", "install"], tree, env)


def outside_libraries(program: Path) -> list[str]:
    """Libraries that a Mac without Homebrew does not have."""
    listed = subprocess.run(["otool", "-L", str(program)], check=True, capture_output=True, text=True).stdout.splitlines()[1:]
    return [line.split()[0] for line in listed if not line.split()[0].startswith(("/usr/lib/", "/System/"))]


def source_note(lock: dict) -> str:
    rows = "".join(f"{name} {source['version']}\n  Licence: {source['license']}\n  Source:  {source.get('git') or source['url']}\n"
                   + (f"  SHA-256: {source['sha256']}\n" if "sha256" in source else f"  Commit:  {source['version']}\n")
                   for name, source in lock["sources"].items())
    return f"""FFMPEG IN THE MACOS APP

SmoothCast includes FFmpeg {lock['version']} (the programs ffmpeg and ffprobe) under the GNU General
Public License, version 2 or later. SmoothCast built it from the sources below, without changes.

You may ask for, change and share the source code. Every release has it, with the build script, as
{SOURCE_ARCHIVE} beside the app:
https://github.com/gmanldn/smoothcast/releases

Options: {lock['configure']}

{rows}
Each licence text is in this folder.
"""


def build(out: Path) -> None:
    lock = load_lock()
    if out.exists():
        raise BuildError(f"{out} exists; remove it first")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sc-ffmpeg-") as temp:
        work = Path(temp).resolve()
        archives, prefix, staged = work / "sources", work / "prefix", work / "staged"
        licences = staged / "licences"
        for folder in (archives, prefix, licences):
            folder.mkdir(parents=True)
        packages = f"{prefix}/lib/pkgconfig"
        env = {**os.environ, "MACOSX_DEPLOYMENT_TARGET": lock["minimum_macos"], "PKG_CONFIG_PATH": packages,
               "PKG_CONFIG_LIBDIR": f"{packages}:/usr/lib/pkgconfig"}  # never Homebrew's libraries
        for name, source in lock["sources"].items():
            archive = (fetch_git if "git" in source else fetch)(name, source, archives)
            place = work / name
            place.mkdir()
            tree = unpack(archive, place)
            for text in source["texts"]:
                shutil.copyfile(tree / text, licences / f"{name}-{Path(text).name}")
            if name != "ffmpeg":
                build_library(name, tree, prefix, env)
                continue
            step(name, ["./configure", f"--prefix={prefix}", "--pkg-config-flags=--static", f"--extra-cflags=-I{prefix}/include",
                        f"--extra-ldflags=-L{prefix}/lib", "--extra-libs=-liconv", *lock["configure"].split()], tree, env)
            step(name, ["make", f"-j{os.cpu_count() or 2}", *TOOLS], tree, env)
            for tool in TOOLS:
                shutil.copy(tree / tool, staged / tool)
        for tool in TOOLS:
            subprocess.run(["strip", str(staged / tool)], check=True)
            subprocess.run(["codesign", "--force", "--sign", "-", str(staged / tool)], check=True)
            if foreign := outside_libraries(staged / tool):
                raise BuildError(f"{tool} needs libraries that a Mac does not have: {', '.join(foreign)}")
            print(f"{tool}: {(staged / tool).stat().st_size} bytes")
        (licences / "README.txt").write_text(source_note(lock), encoding="utf-8")
        with tarfile.open(staged / SOURCE_ARCHIVE, "w:gz", compresslevel=1) as bundle:  # the sources are compressed already
            for path in (*sorted(archives.iterdir()), LOCK_FILE, Path(__file__).resolve()):
                bundle.add(path, arcname=f"smoothcast-macos-ffmpeg-source/{path.name}")
        shutil.copytree(staged, out)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "build" / "macos-ffmpeg")
    try:
        build(parser.parse_args().out.resolve())
    except (BuildError, OSError, subprocess.SubprocessError) as exc:
        print(f"FFmpeg build failed: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
