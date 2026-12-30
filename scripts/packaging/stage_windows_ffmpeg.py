"""Fetch, verify and stage the pinned Windows x64 FFmpeg payload (#529).

``packaging/windows-ffmpeg.lock.json`` names one exact build: its https address, size, SHA-256, licence, source
code and the SHA-256 of every file that gets installed. This module downloads that archive, proves it matches,
and extracts exactly the allowed files, fail-closed, into a fresh directory that is renamed into place
atomically. ``check_staged`` proves the same thing again for a folder that is about to be packaged or that an
installer has written. Nothing here executes a downloaded binary.

    python scripts/packaging/stage_windows_ffmpeg.py --out build/windows-ffmpeg
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import re
import shutil
import struct
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
LOCK_FILE = ROOT / "packaging" / "windows-ffmpeg.lock.json"
NOTICES_FILE = ROOT / "packaging" / "windows-ffmpeg" / "THIRD_PARTY_NOTICES.txt"
TOOLS = ("ffmpeg.exe", "ffprobe.exe", "ffplay.exe")
REQUIRED_NOTICES = ("THIRD_PARTY_NOTICES.txt", "LICENSE.txt", "PROVENANCE.txt")
MIN_FFMPEG_MAJOR = 5
MAX_ARCHIVE = 400 * 1024 * 1024
MAX_MEMBER = 300 * 1024 * 1024
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_NAME = re.compile(r"[A-Za-z0-9_.\-]{1,100}\Z")


class StageError(ValueError):
    pass


def validate_lock(lock) -> dict:
    if not isinstance(lock, dict):
        raise StageError("lock must be an object")
    miss = [k for k in ("version", "url", "filename", "sha256", "size", "license", "configure", "tools") if k not in lock]
    if miss:
        raise StageError(f"lock missing: {', '.join(miss)}")
    if not str(lock["url"]).startswith("https://") or not _NAME.match(str(lock["filename"])):
        raise StageError("lock url must be https and filename plain")
    if not isinstance(lock["sha256"], str) or not _SHA.match(lock["sha256"]):
        raise StageError("lock sha256 must be 64 lowercase hex")
    if not isinstance(lock["size"], int) or isinstance(lock["size"], bool) or not 0 < lock["size"] <= MAX_ARCHIVE:
        raise StageError("lock size out of range")
    tools = lock["tools"]
    if not isinstance(tools, (list, tuple)) or not all(isinstance(t, str) for t in tools) or sorted(tools) != sorted(TOOLS):
        raise StageError("lock must list exactly ffmpeg.exe, ffprobe.exe and ffplay.exe")
    dlls = lock.get("dlls", [])
    if not isinstance(dlls, (list, tuple)):
        raise StageError("lock dlls must be a list")
    for d in dlls:
        if not (isinstance(d, str) and _NAME.match(d) and d.lower().endswith(".dll")):
            raise StageError(f"bad dll name: {d!r}")
    rename = lock.get("rename", {})
    if not isinstance(rename, dict) or not all(isinstance(v, str) and _NAME.match(v) for v in rename.values()):
        raise StageError("lock rename must map archive names to plain names")
    files = lock.get("files", {})
    if not isinstance(files, dict) or not all(
            _NAME.match(name) and isinstance(digest, str) and _SHA.match(digest) for name, digest in files.items()):
        raise StageError("lock files must map plain names to SHA-256")
    return lock


def load_lock(path: Path = LOCK_FILE) -> dict:
    """The checked-in lock; it must also pin every installed file and say where the source code is."""
    try:
        lock = validate_lock(json.loads(Path(path).read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise StageError(f"cannot use {Path(path).name}: {exc}") from None
    unpinned = sorted((set(TOOLS) | set(lock.get("dlls", [])) | set(REQUIRED_NOTICES)) - set(lock.get("files", {})))
    if unpinned:
        raise StageError(f"lock pins no SHA-256 for: {', '.join(unpinned)}")
    source = lock.get("source")
    if (not isinstance(source, dict) or not str(source.get("url", "")).startswith("https://")
            or not _SHA.match(str(source.get("sha256", "")))):
        raise StageError("lock must name the source archive and its SHA-256")
    return lock


def provenance_text(lock: dict) -> str:
    """PROVENANCE.txt: what is installed, where it came from and how to get the source."""
    source = lock["source"]
    return f"""FFMPEG FOR WINDOWS, AS INCLUDED WITH SMOOTHCAST

Version:       {lock["version"]}
Built by:      {lock["publisher"]}
Download:      {lock["url"]}
SHA-256:       {lock["sha256"]}
Size:          {lock["size"]} bytes
Licence:       GNU General Public License, version 3 or later (LICENSE.txt)
Changes:       none; SmoothCast installs the published files as they are

Build options: {lock["configure"]}

SOURCE CODE

You may ask for, change and share the source code of these programs under the
GNU General Public License. It is available from the same kind of place as the
programs, at no charge:

FFmpeg source: {source["url"]}
SHA-256:       {source["sha256"]}
Commit:        {source["commit"]}

BUILD-README.txt lists the libraries built into the programs and their versions.
THIRD_PARTY_NOTICES.txt gives each library's source address and licence.

If an address stops working, or you need the source of a library and cannot find
the matching version, ask at https://github.com/gmanldn/smoothcast/issues.
"""


def repo_notices(lock: dict) -> dict[str, bytes]:
    """The notices SmoothCast supplies itself, with LF line ends whatever the checkout uses."""
    try:
        third_party = NOTICES_FILE.read_text(encoding="utf-8")
    except OSError as exc:
        raise StageError(f"cannot read {NOTICES_FILE.name}: {exc}") from None
    return {"THIRD_PARTY_NOTICES.txt": third_party.encode("utf-8"),
            "PROVENANCE.txt": provenance_text(lock).encode("utf-8")}


def fetch(lock: dict, *, attempts: int = 3, opener=urllib.request.urlopen, sleep=time.sleep) -> bytes:
    """Download the locked archive over https and return its bytes only if they match the lock."""
    validate_lock(lock)
    request = urllib.request.Request(lock["url"], headers={"User-Agent": "packaging-build"})
    problem: Exception | None = None
    for attempt in range(attempts):
        if attempt:
            sleep(5 * attempt)
        try:
            with opener(request, timeout=60) as response:
                if response.status != 200 or not response.geturl().startswith("https://"):
                    raise StageError(f"download answered {response.status} from an unexpected place")
                data = response.read(lock["size"] + 1)
            verify_artifact(data, lock)
            return data
        except (OSError, StageError) as exc:
            problem = exc
    raise StageError(f"cannot download {lock['filename']}: {problem}")


def verify_artifact(data: bytes, lock: dict) -> None:
    if len(data) != lock["size"]:
        raise StageError("archive size does not match the lock (truncated or replaced)")
    if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), lock["sha256"]):
        raise StageError("archive SHA-256 does not match the lock")


def pe_is_x64(data: bytes) -> bool:
    if len(data) < 0x40 or data[:2] != b"MZ":
        return False
    off = struct.unpack_from("<I", data, 0x3C)[0]
    if off + 6 > len(data) or data[off:off + 4] != b"PE\0\0":
        return False
    return struct.unpack_from("<H", data, off + 4)[0] == 0x8664


def check_staged(folder: Path, lock: dict) -> list[str]:
    """Every difference between ``folder`` and the lock, naming the file; empty means exact."""
    folder, expected = Path(folder), lock["files"]
    if not folder.is_dir():
        return ["the ffmpeg folder is missing"]
    actual = {path.name for path in folder.iterdir()}
    problems = [f"missing: {name}" for name in sorted(set(expected) - actual)]
    problems += [f"not in the lock: {name}" for name in sorted(actual - set(expected))]
    for name in sorted(set(expected) & actual):
        path = folder / name
        if path.is_symlink() or not path.is_file():
            problems.append(f"not a regular file: {name}")
            continue
        with path.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest() if sys.version_info >= (3, 11) else \
                hashlib.sha256(handle.read()).hexdigest()
        if not hmac.compare_digest(digest, expected[name]):
            problems.append(f"differs from the lock: {name}")
    return problems


def stage(archive: bytes, lock: dict, dest: Path, notices: dict[str, bytes] | None = None) -> list[str]:
    """Verify then extract only allow-listed members (flattened by basename) into ``dest``. -> staged names.

    ``notices`` are files SmoothCast supplies because the archive has none; the lock's ``files``
    pin them like everything else.
    """
    validate_lock(lock)
    verify_artifact(archive, lock)
    allowed = set(TOOLS) | set(lock.get("dlls", [])) | set(REQUIRED_NOTICES) | set(lock.get("extra_files", []))
    rename = lock.get("rename", {})
    dest = Path(dest)
    tmp = Path(tempfile.mkdtemp(prefix=".stage-", dir=dest.parent if dest.parent.exists() else None))
    try:
        try:
            zf = zipfile.ZipFile(io.BytesIO(archive))
        except zipfile.BadZipFile as exc:
            raise StageError("archive is not a valid zip") from exc
        got: dict[str, bytes] = {}
        total = 0
        for info in zf.infolist():
            if info.is_dir():
                continue
            p = PurePosixPath(info.filename.replace("\\", "/"))
            if p.is_absolute() or ".." in p.parts or ":" in info.filename or (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise StageError(f"unsafe archive member: {info.filename!r}")
            base = rename.get(p.name, p.name)
            if base not in allowed:
                continue                                  # unexpected files are never installed
            if base in got:
                raise StageError(f"duplicate member: {base}")
            if info.file_size > MAX_MEMBER:
                raise StageError(f"member too large: {base}")
            total += info.file_size
            if total > MAX_ARCHIVE:
                raise StageError("archive expands too large")
            got[base] = zf.read(info)
        for name, blob in (notices or {}).items():
            if name in got:
                raise StageError(f"duplicate member: {name}")
            got[name] = blob
        for t in TOOLS:
            if t not in got:
                raise StageError(f"missing tool: {t}")
            if not pe_is_x64(got[t]):
                raise StageError(f"{t} is not a Windows x64 executable")
        for d in lock.get("dlls", []):
            if d not in got:
                raise StageError(f"missing declared dll: {d}")
        for n in REQUIRED_NOTICES:
            if n not in got:
                raise StageError(f"missing notice file: {n}")
        for name, blob in got.items():
            (tmp / name).write_bytes(blob)
        if "files" in lock and (problems := check_staged(tmp, lock)):
            raise StageError("; ".join(problems))
        if dest.exists():
            shutil.rmtree(dest)
        tmp.rename(dest)
        return sorted(got)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)            # no partial staged destination remains
        raise


def parse_major(version_text: str) -> int | None:
    m = re.search(r"(?:ffmpeg|ffprobe|ffplay) version\s+(?:n)?(\d+)\.", version_text or "")
    return int(m.group(1)) if m else None


def check_capabilities(version_text: str, encoders_text: str, filters_text: str, need_encoders=("libx264", "aac"),
                       need_filters=("subtitles", "loudnorm", "aresample")) -> list[str]:
    """Exact missing features (empty = OK). Inputs are captured ``-version``, ``-encoders`` and ``-filters`` output."""
    missing = []
    major = parse_major(version_text)
    if major is None:
        missing.append("version: unreadable")
    elif major < MIN_FFMPEG_MAJOR:
        missing.append(f"version: {major} < {MIN_FFMPEG_MAJOR}")
    def words(t):
        return set(re.findall(r"[A-Za-z0-9_]+", t or ""))
    enc, fil = words(encoders_text), words(filters_text)
    missing += [f"encoder: {e}" for e in need_encoders if e not in enc]
    missing += [f"filter: {f}" for f in need_filters if f not in fil]
    return missing


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Download, verify and stage the locked Windows FFmpeg files")
    parser.add_argument("--out", type=Path, required=True, help="new folder for the verified files")
    parser.add_argument("--archive", type=Path, help="use this copy of the archive; it must still match the lock")
    options = parser.parse_args(argv)
    try:
        lock = load_lock()
        data = options.archive.read_bytes() if options.archive else fetch(lock)
        options.out.parent.mkdir(parents=True, exist_ok=True)
        names = stage(data, lock, options.out, repo_notices(lock))
    except (StageError, OSError) as exc:
        print(f"Windows FFmpeg was not staged: {exc}", file=sys.stderr)
        return 1
    print(f"FFmpeg {lock['version']} matches the lock: {', '.join(names)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
