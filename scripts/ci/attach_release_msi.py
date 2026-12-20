"""Verify the Windows MSI against a release tag before it is attached to the release.

Stdlib only. The release-tag packaging run builds ``SmoothCast-<version>-x64.msi`` and a
``.sha256`` sidecar; this refuses to hand anything to ``gh release upload`` unless there is
exactly one MSI, its name carries the tag's version, and the sidecar matches its bytes.
It never signs, never publishes and never reads a credential.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import sys

_TAG = re.compile(r"v(\d+\.\d+\.\d+)")
_SIDECAR = re.compile(r"([0-9a-f]{64})\s+\*?(\S+)\s*")


class AttachRefused(RuntimeError):
    """The artefact does not match the tag; nothing may be uploaded."""


def verify(directory: Path, tag: str) -> list[Path]:
    """Return ``[msi, sidecar]`` for upload, or raise ``AttachRefused``."""
    match = _TAG.fullmatch(tag)
    if match is None:
        raise AttachRefused(f"not a release tag: {tag!r}")
    name = f"SmoothCast-{match.group(1)}-x64.msi"
    found = sorted(path.name for path in directory.glob("*.msi"))
    if found != [name]:
        raise AttachRefused(f"expected exactly {name}; found {found or 'no MSI'}")
    msi, sidecar = directory / name, directory / (name + ".sha256")
    if not sidecar.is_file():
        raise AttachRefused(f"missing checksum file {sidecar.name}")
    parsed = _SIDECAR.fullmatch(sidecar.read_text(encoding="utf-8", errors="replace"))
    if parsed is None or parsed.group(2) != name:
        raise AttachRefused(f"{sidecar.name} does not name {name}")
    digest = hashlib.sha256()
    with msi.open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    if digest.hexdigest() != parsed.group(1):
        raise AttachRefused(f"{name} does not match its sha256")
    return [msi, sidecar]


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: attach_release_msi.py DIRECTORY TAG", file=sys.stderr)
        return 2
    try:
        files = verify(Path(argv[0]), argv[1])
    except AttachRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    print("\n".join(str(path) for path in files))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
