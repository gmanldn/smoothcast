#!/usr/bin/env python3
"""Build a reviewable Chrome Web Store candidate from the canonical Companion files.

No upload, credentials, network, browser or application state is involved.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import zipfile

EXPECTED_FILES = frozenset({
    "manifest.json", "collector.js", "worker.js", "popup.html", "popup.js",
    "icon-16.png", "icon-48.png", "icon-128.png",
})
MANIFEST_KEYS = frozenset({
    "manifest_version", "name", "version", "description", "minimum_chrome_version",
    "permissions", "optional_host_permissions", "action", "background", "icons",
})
ICONS = {str(size): f"icon-{size}.png" for size in (16, 48, 128)}


def _version(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){0,3}", value):
        raise ValueError("Invalid Chrome extension version")
    parts = [int(part) for part in value.split(".")]
    if not any(parts) or any(part > 65535 for part in parts):
        raise ValueError("Invalid Chrome extension version")
    return value


def validate(files: dict[str, bytes]) -> str:
    """Fail closed on package inventory or manifest privilege/entrypoint drift."""
    if files.keys() != EXPECTED_FILES or any(not data for data in files.values()):
        raise ValueError("Unexpected or missing Companion package files")
    manifest = json.loads(files["manifest.json"])
    if not isinstance(manifest, dict) or manifest.keys() != MANIFEST_KEYS:
        raise ValueError("Unexpected Companion manifest fields; review store policy")
    if manifest["manifest_version"] != 3 or manifest["name"] != "SmoothCast Companion":
        raise ValueError("Unexpected Companion manifest identity")
    if manifest["permissions"] != ["activeTab", "scripting", "storage"]:
        raise ValueError("Unexpected Companion permissions")
    if manifest["optional_host_permissions"] != ["http://*/*", "https://*/*"]:
        raise ValueError("Unexpected Companion optional host permissions")
    if manifest["background"] != {"service_worker": "worker.js"}:
        raise ValueError("Unexpected Companion background entrypoint")
    if manifest["action"] != {
        "default_title": "SmoothCast Companion", "default_popup": "popup.html",
        "default_icon": {size: ICONS[size] for size in ("16", "48")},
    } or manifest["icons"] != ICONS:
        raise ValueError("Unexpected Companion action or icons")
    for name in ICONS.values():
        if not files[name].startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError(f"Invalid PNG signature: {name}")
    return _version(manifest["version"])


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_package(files: dict[str, bytes]) -> tuple[bytes, dict]:
    """Deterministic archive and receipt for identical canonical input bytes."""
    version = validate(files)
    out = io.BytesIO()
    # Stored entries avoid compressor-version differences; files are small.
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_STORED) as bundle:
        for name, data in sorted(files.items()):
            entry = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            bundle.writestr(entry, data)
    archive = out.getvalue()
    receipt = {
        "schema": 1,
        "extension_version": version,
        "archive_sha256": _sha(archive),
        "files_sha256": {name: _sha(data) for name, data in sorted(files.items())},
    }
    return archive, receipt


def write_package(output: Path, files: dict[str, bytes]) -> tuple[Path, Path]:
    archive, receipt = build_package(files)
    stem = f"smoothcast-companion-{receipt['extension_version']}"
    paths = (output / f"{stem}.zip", output / f"{stem}.sha256.json")
    data = (archive, (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    output.mkdir(parents=True, exist_ok=True)
    # Do not silently replace an existing version with different bytes.
    for path, body in zip(paths, data):
        if path.exists() and path.read_bytes() != body:
            raise FileExistsError(f"Different candidate already exists: {path}")
    for path, body in zip(paths, data):
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(body)
    return paths


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Candidate output directory")
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    import sender_companion_files

    for path in write_package(args.output, sender_companion_files.files()):
        print(path)


if __name__ == "__main__":
    main()
