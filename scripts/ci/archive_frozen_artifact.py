"""Archive PyInstaller's onedir artefact, preserving Unix symlinks/modes."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import platform
import shutil
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def archive(dist: Path) -> Path:
    system = platform.system().lower()
    package = dist / ("SmoothCast.app" if system == "darwin" else "SmoothCast")
    if not package.is_dir():
        raise FileNotFoundError(package)
    suffix = ".zip" if system == "windows" else ".tar.gz"
    destination = dist / f"smoothcast-{system}{suffix}"
    checksum = destination.with_suffix(destination.suffix + ".sha256")
    # Keep an existing artefact untouched until the replacement is complete
    # and hashed. Both renames are atomic individually, not as a pair: the
    # existing downstream checksum gate must still verify the final bytes.
    with tempfile.TemporaryDirectory(prefix=".smoothcast-archive-", dir=dist) as scratch:
        staged = Path(scratch) / destination.name
        if system == "windows":
            shutil.make_archive(str(staged.with_suffix("")), "zip", root_dir=dist,
                                base_dir=package.name)
        else:
            with tarfile.open(staged, "w:gz") as handle:
                handle.add(package, arcname=package.name)
        staged_checksum = Path(scratch) / checksum.name
        staged_checksum.write_text(f"{sha256_file(staged)}  {destination.name}\n",
                                   encoding="utf-8", newline="\n")
        os.replace(staged, destination)
        os.replace(staged_checksum, checksum)
    return destination


if __name__ == "__main__":
    print(archive(Path(sys.argv[1]) if len(sys.argv) == 2 else ROOT / "dist"))
