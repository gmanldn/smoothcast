"""Assemble an unsigned Debian package from a reviewed native frozen payload.

The caller must supply the canonical version, audited runtime dependencies and
copyright notice and maintainer identity. This does not qualify the payload or publish a package.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile


BUILD_TARGETS = {"debian-13": ("debian", "13"), "ubuntu-24.04": ("ubuntu", "24.04"),
                 "ubuntu-26.04": ("ubuntu", "26.04")}


def validate_build_target(target: str, release_text: str, architecture: str) -> None:
    """Never treat a native build on one distribution as another target."""
    if target not in BUILD_TARGETS:
        raise ValueError("unsupported native package target")
    if architecture != "amd64":
        raise ValueError("native amd64 builder required")
    fields = {}
    for line in release_text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key in ("ID", "VERSION_ID"):
            if key in fields:
                raise ValueError("ambiguous builder OS identity")
            fields[key] = value.strip('"')
    if (fields.get("ID"), fields.get("VERSION_ID")) != BUILD_TARGETS[target]:
        raise ValueError(f"native {target} builder required")


# Ubuntu stops ordinary programs from creating the worker's isolated space; Debian does not (#10498).
LINK_HELPER = Path(__file__).resolve().parents[2] / "packaging/ubuntu/link_namespace.c"
LINK_HELPER_FLAGS = ("-std=gnu11", "-D_GNU_SOURCE", "-O2", "-Wall", "-Wextra", "-Werror",
                     "-fstack-protector-strong", "-U_FORTIFY_SOURCE", "-D_FORTIFY_SOURCE=2",
                     "-fPIE", "-pie", "-Wl,-z,relro,-z,now")


def compile_link_helper(output: Path) -> None:
    subprocess.run(["/usr/bin/cc", *LINK_HELPER_FLAGS, "-o", str(output), str(LINK_HELPER)],
                   check=True, timeout=60)


DESKTOP_ENTRY = (
    "[Desktop Entry]\nType=Application\nName=SmoothCast\n"
    "Comment=Play media on compatible TVs and room screens\n"
    "Exec=/usr/bin/smoothcast\nTerminal=false\n"
    "Categories=AudioVideo;Video;Audio;\nKeywords=cast;chromecast;stream;video;audio;\n")


def _validate_payload(payload: Path) -> None:
    if payload.is_symlink() or not payload.is_dir():
        raise ValueError("payload must be a real directory")
    for name in ("SmoothCast", "SmoothCastCLI"):
        entry = payload / name
        if entry.is_symlink() or not entry.is_file() or not os.access(entry, os.X_OK):
            raise ValueError(f"missing native executable: {name}")
    root = payload.resolve()
    for entry in payload.rglob("*"):
        mode = entry.lstat().st_mode
        if stat.S_ISLNK(mode):
            target = Path(os.readlink(entry))
            if (target.is_absolute()
                    or not Path(os.path.abspath(entry.parent / target)).is_relative_to(root)
                    or not entry.resolve(strict=True).is_relative_to(root)):
                raise ValueError(f"unsafe payload symlink: {entry.name}")
        elif not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)) or mode & 0o6000:
            raise ValueError(f"unsafe payload entry: {entry.name}")


def _normalise_modes(root: Path) -> None:
    """Apply package-owned modes only to the private staged copy, not the source."""
    root.chmod(0o755)
    for entry in root.rglob("*"):
        mode = entry.lstat().st_mode
        if stat.S_ISLNK(mode):
            continue
        if stat.S_ISDIR(mode):
            entry.chmod(0o755)
        elif stat.S_ISREG(mode):
            entry.chmod(0o755 if mode & 0o111 else 0o644)
        else:
            raise ValueError(f"unsafe staged entry: {entry.name}")


def _write_md5sums(root: Path) -> None:
    """Inventory every regular installed file so dpkg --verify can detect drift."""
    lines = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if relative.parts[0] == "DEBIAN" or path.is_symlink() or not path.is_file():
            continue
        digest = hashlib.md5(path.read_bytes(), usedforsecurity=False).hexdigest()
        lines.append(f"{digest}  {relative.as_posix()}\n")
    (root / "DEBIAN" / "md5sums").write_text("".join(lines), encoding="utf-8")


# Debian 13 runtime Depends: the frozen payload bundles Python and modules, so only
# the external ffmpeg/ffprobe binaries and glibc-level libraries are declared.
DEBIAN_13_DEPENDS = "ffmpeg, libc6 (>= 2.41), libgcc-s1, libstdc++6, zlib1g"
# The isolated search and download worker needs these. They are Depends, so that apt always brings
# them and the distribution keeps them patched: downloads then work without any setup (#10789). Ubuntu
# keeps aria2 and slirp4netns in universe; where that is switched off, the package does not install.
# The worker runs on the distribution's Python, not on the frozen payload's (src/link_provision.py).
WORKER_TOOLS = "aria2, bubblewrap, curl, iproute2, nftables, python3 (>= 3.10), slirp4netns"
# YouTube needs a JavaScript runtime. Ubuntu 24.04's QuickJS is older than yt-dlp accepts, so that
# package brings one of its own (#10703).
QUICKJS = "quickjs (>= 2025.04.26)"


def worker_tools(target: str) -> str:
    return WORKER_TOOLS if target == "ubuntu-24.04" else f"{WORKER_TOOLS}, {QUICKJS}"


_DEPENDS_RE = r"[A-Za-z0-9.+:(), |<>=~\-]+"


def build(payload: Path, output: Path, *, version: str, dependencies: str,
          copyright_notice: Path, maintainer: str, source_sha: str | None = None,
          target: str = "debian-13") -> Path:
    """Stage a native amd64 package without installing or modifying the source."""
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", version):
        raise ValueError("expected canonical three-part version")
    if not dependencies.strip() or not re.fullmatch(_DEPENDS_RE, dependencies):
        raise ValueError("expected audited single-line Debian dependencies")
    if not re.fullmatch(r"[^<>\r\n]+ <[^<>\s@]+@[^<>\s@]+>", maintainer):
        raise ValueError("expected reviewed maintainer name and email")
    if source_sha is not None and not re.fullmatch(r"[0-9a-f]{40}", source_sha):
        raise ValueError("expected a full lowercase Git commit SHA")
    if not copyright_notice.is_file() or not copyright_notice.stat().st_size:
        raise ValueError("reviewed copyright notice is required")
    validate_build_target(target, Path("/etc/os-release").read_text(encoding="utf-8"),
                          subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip())
    payload = payload.absolute()
    _validate_payload(payload)
    output = output.resolve()
    if output.is_relative_to(payload.resolve()):
        raise ValueError("output must be outside payload")
    output.mkdir(parents=True, exist_ok=True)
    destination = output / f"smoothcast_{version}_amd64.deb"
    checksum_destination = destination.with_suffix(destination.suffix + ".sha256")
    if (destination.exists() or destination.is_symlink()
            or checksum_destination.exists() or checksum_destination.is_symlink()):
        raise FileExistsError(destination)
    with tempfile.TemporaryDirectory(prefix="sc-deb-", dir=output) as temp:
        work = Path(temp)
        root = work / "root"
        control = root / "DEBIAN"
        control.mkdir(parents=True)
        (control / "control").write_text(
            f"Package: smoothcast\nVersion: {version}\nArchitecture: amd64\n"
            f"Section: video\nPriority: optional\nMaintainer: {maintainer}\n"
            f"Depends: {dependencies}, {worker_tools(target)}\nBuild-Target: {target}\nDescription: SmoothCast media player and mesh\n"
            + (f"Source-Sha: {source_sha}\n" if source_sha else ""),
            encoding="utf-8",
        )
        shutil.copytree(payload, root / "usr/lib/smoothcast", symlinks=True)
        launcher = root / "usr/bin/smoothcast"
        launcher.parent.mkdir(parents=True)
        launcher.write_text('#!/bin/sh\nexec /usr/lib/smoothcast/SmoothCast "$@"\n', encoding="utf-8")
        launcher.chmod(0o755)
        applications = root / "usr/share/applications"
        applications.mkdir(parents=True)
        (applications / "smoothcast.desktop").write_text(DESKTOP_ENTRY, encoding="utf-8")
        docs = root / "usr/share/doc/smoothcast"
        docs.mkdir(parents=True)
        shutil.copyfile(copyright_notice, docs / "copyright")
        if target == "ubuntu-24.04":
            from . import build_quickjs  # others import this file without its package
            build_quickjs.build(root / "usr/lib/smoothcast/qjs", docs / "QuickJS-LICENSE")
        _normalise_modes(root)
        if BUILD_TARGETS[target][0] == "ubuntu":
            # The package's only privileged file, set after every mode above was made plain.
            helper = root / "usr/lib/smoothcast/link-namespace"
            if helper.exists() or helper.is_symlink():
                raise ValueError("payload already has a link-namespace")
            compile_link_helper(helper)
            helper.chmod(0o4755)
        _write_md5sums(root)
        candidate = work / destination.name
        subprocess.run(["dpkg-deb", "--root-owner-group", "--build", str(root), str(candidate)],
                       check=True, capture_output=True, text=True, timeout=300)
        digest = hashlib.sha256()
        with candidate.open("rb") as package:
            for chunk in iter(lambda: package.read(1024 * 1024), b""):
                digest.update(chunk)
        checksum_candidate = work / checksum_destination.name
        checksum_candidate.write_text(
            f"{digest.hexdigest()}  {destination.name}\n", encoding="ascii")
        # Atomic no-clobber publication; a concurrent builder cannot replace either file.
        os.link(candidate, destination)
        try:
            os.link(checksum_candidate, checksum_destination)
        except BaseException:
            # Roll back only our package link if sidecar publication fails.
            if destination.samefile(candidate):
                destination.unlink()
            raise
    return destination
