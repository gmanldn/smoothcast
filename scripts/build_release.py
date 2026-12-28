#!/usr/bin/env python3
"""Build native SmoothCast release artefacts with the checked-in PyInstaller spec.

Builds are deliberately opt-in and never launch a browser, media player or TV.
Use a supported native CPython interpreter with the packaging dependencies.
"""
from __future__ import annotations

import argparse
import importlib.metadata
import os
import re
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "packaging" / "SmoothCast.spec"
BUILD_COMMIT = ROOT / "build" / "pyinstaller" / "build_commit.txt"
ICONS = ROOT / "build" / "pyinstaller" / "icons"
sys.path.insert(0, str(ROOT / "src"))
from version import __version__ as CANONICAL_VERSION


class BuildError(RuntimeError):
    pass


def check_environment() -> None:
    if sys.version_info < (3, 10):
        raise BuildError("Python 3.10+ is required")
    try:
        version = importlib.metadata.version("pyinstaller")
        match = re.match(r"(\d+)\.(\d+)", version)
        if match is None:
            raise BuildError(f"Cannot parse the installed PyInstaller version {version!r}; 6.21+ is required")
        if (int(match.group(1)), int(match.group(2))) < (6, 21):
            raise BuildError("PyInstaller 6.21+ is required")
    except importlib.metadata.PackageNotFoundError as exc:
        raise BuildError("Install the packaging extra: python -m pip install -e '.[packaging]'") from exc
    try:
        import catt.cli  # noqa: F401
    except ImportError as exc:
        raise BuildError("catt is missing; install SmoothCast's project dependencies") from exc
    if not SPEC.is_file():
        raise BuildError("Canonical packaging spec is missing")


def make_icons() -> None:
    """Derive reproducible OS icons from the committed SmoothCast PNG."""
    try:
        from PIL import Image
    except ImportError as exc:
        raise BuildError("Pillow is required for Windows/macOS packaging") from exc
    with Image.open(ROOT / "data" / "cast-control.png") as source:
        artwork = source.convert("RGBA")
    ICONS.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        artwork.resize((256, 256), Image.Resampling.LANCZOS).save(
            ICONS / "SmoothCast.ico", format="ICO",
            sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
        )
    elif sys.platform == "darwin":
        artwork.resize((1024, 1024), Image.Resampling.LANCZOS).save(
            ICONS / "SmoothCast.icns", format="ICNS",
        )


def write_build_commit() -> None:
    """Record the source commit for the bundle, so ``--version`` can name it."""
    try:
        revision = subprocess.run(
            [os.environ.get("SMOOTHCAST_GIT") or "git", "rev-parse", "--verify", "HEAD"],
            cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        revision = os.environ.get("GITHUB_SHA", "")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise BuildError("Cannot identify the full Git source revision")
    BUILD_COMMIT.parent.mkdir(parents=True, exist_ok=True)
    BUILD_COMMIT.write_text(revision + "\n", encoding="ascii")


def build() -> None:
    check_environment()
    write_build_commit()
    if sys.platform in {"win32", "darwin"}:
        make_icons()
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--workpath", str(ROOT / "build" / "pyinstaller" / "work"),
        "--distpath", str(ROOT / "dist"), str(SPEC),
    ]
    subprocess.run(command, cwd=ROOT, check=True)
    from ci.verify_frozen_artifact import verify

    verify(ROOT / "dist")
    print("SmoothCast PyInstaller packaging and headless artefact checks passed.")


def build_debian_package(*, dependencies: str, maintainer: str,
                         copyright_notice: Path, output: Path, target: str = "debian-13") -> Path:
    """Build the verified native payload and assemble an unsigned Debian package.

    Dependencies and maintainer identity are explicit inputs because they must
    come from a reviewed Debian runtime audit and owner-approved contact.
    """
    if sys.platform != "linux":
        raise BuildError("Debian packages must be built on native Debian Linux")
    revision = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"], cwd=ROOT,
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise BuildError("Cannot identify the full Git source revision")
    clean = subprocess.run(
        ["git", "diff-index", "--quiet", "HEAD", "--"], cwd=ROOT,
        check=False,
    )
    if clean.returncode == 1:
        raise BuildError("Refusing Debian packaging from a modified tracked source tree")
    if clean.returncode != 0:
        raise BuildError("Cannot verify whether the tracked source tree is clean")

    build()
    from ci.build_debian_deb import build as assemble_debian

    package = assemble_debian(
        ROOT / "dist" / "SmoothCast", output,
        version=CANONICAL_VERSION, dependencies=dependencies,
        copyright_notice=copyright_notice, maintainer=maintainer,
        source_sha=revision, target=target,
    )
    print(f"Built unsigned Debian package: {package}")
    return package


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Only verify build dependencies")
    parser.add_argument("--debian", action="store_true", help="Build a native amd64 .deb package")
    parser.add_argument("--debian-target", choices=("debian-13", "ubuntu-24.04", "ubuntu-26.04"),
                        help="Explicit native build target (default: Debian 13)")
    parser.add_argument(
        "--debian-dependencies",
        help="reviewed Debian Depends field from the native runtime/linkage audit",
    )
    parser.add_argument(
        "--debian-maintainer",
        help="owner-approved Debian maintainer identity, e.g. 'Name <email@example.org>'",
    )
    parser.add_argument(
        "--debian-copyright", type=Path, default=ROOT / "LICENSE",
        help="reviewed Debian copyright notice (default: LICENSE)",
    )
    parser.add_argument(
        "--debian-output", type=Path, default=ROOT / "dist",
        help="output directory for the .deb (default: dist)",
    )
    options = parser.parse_args(argv)
    try:
        if options.debian and options.check:
            raise BuildError("--check cannot be combined with --debian")
        if options.debian and (not options.debian_dependencies or not options.debian_maintainer):
            raise BuildError("--debian requires reviewed --debian-dependencies and --debian-maintainer")
        if not options.debian and any((options.debian_dependencies, options.debian_maintainer, options.debian_target)):
            raise BuildError("Debian metadata options require --debian")
        check_environment()
        if options.debian:
            build_debian_package(
                dependencies=options.debian_dependencies,
                maintainer=options.debian_maintainer,
                copyright_notice=options.debian_copyright,
                output=options.debian_output, target=options.debian_target or "debian-13",
            )
        elif not options.check:
            build()
        else:
            print("Native PyInstaller build prerequisites are available.")
    except (BuildError, subprocess.CalledProcessError, OSError, ValueError) as exc:
        print(f"Packaging failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
