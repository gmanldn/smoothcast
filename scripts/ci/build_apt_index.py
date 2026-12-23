"""Stage APT metadata for one reviewed Debian package; never publish or sign.

The caller supplies the expected qualified digest and version. Signing,
qualification receipts and atomic publication belong to the release workflow.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import gzip
import hashlib
from pathlib import Path
import re
import shutil
import subprocess


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def stage(package: Path, root: Path, *, version: str, digest: str,
          suite: str, now: datetime) -> Path:
    """Create a new, unpublished repository tree and return its Release path."""
    if suite not in {"stable", "test"}:
        raise ValueError("unknown APT suite")
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", version):
        raise ValueError("invalid package version")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("invalid expected SHA256")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("timezone-aware release timestamp required")
    now = now.astimezone(timezone.utc).replace(microsecond=0)
    filename = f"smoothcast_{version}_amd64.deb"
    if package.name != filename or package.is_symlink() or not package.is_file():
        raise ValueError("unexpected package input")
    # Refuse existing trees; callers must publish only after signing and checks.
    root.mkdir(mode=0o700, parents=False, exist_ok=False)
    try:
        pool = root / "pool/main/s/smoothcast"
        pool.mkdir(parents=True)
        artifact = pool / filename
        shutil.copyfile(package, artifact)
        if sha256(artifact) != digest:
            raise ValueError("package SHA256 mismatch")
        for field, expected in (("Package", "smoothcast"), ("Version", version),
                                ("Architecture", "amd64")):
            value = subprocess.check_output(
                ["dpkg-deb", "-f", str(artifact.resolve()), field], text=True, timeout=30)
            if value.strip() != expected:
                raise ValueError(f"package {field} mismatch")
        release_dir = root / "dists" / suite
        binary = release_dir / "main/binary-amd64"
        binary.mkdir(parents=True)
        index = binary / "Packages"
        contents = subprocess.check_output(
            ["dpkg-scanpackages", "--hash", "sha256", "pool", "/dev/null"],
            cwd=root, timeout=60, stderr=subprocess.PIPE)
        index.write_bytes(contents)
        compressed = binary / "Packages.gz"
        compressed.write_bytes(gzip.compress(contents, mtime=0))
        rows = ["Origin: SmoothCast", "Label: SmoothCast", f"Suite: {suite}",
                f"Codename: {suite}", "Architectures: amd64", "Components: main",
                f"Date: {format_datetime(now, usegmt=True)}",
                f"Valid-Until: {format_datetime(now + timedelta(days=7), usegmt=True)}",
                "SHA256:"]
        for path in (index, compressed):
            rows.append(f" {sha256(path)} {path.stat().st_size} {path.relative_to(release_dir).as_posix()}")
        release = release_dir / "Release"
        release.write_text("\n".join(rows) + "\n", encoding="ascii")
        return release
    except BaseException:
        shutil.rmtree(root)
        raise
