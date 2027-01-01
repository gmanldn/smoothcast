"""Build the pinned QuickJS for a package whose system has none that yt-dlp accepts (#10703).

yt-dlp runs YouTube's own script in it, inside the link sandbox. ``packaging/quickjs.lock.json``
names one source archive with its size and SHA-256. Anything else is refused, and nothing from the
archive runs before that check.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

LOCK = Path(__file__).resolve().parents[2] / "packaging" / "quickjs.lock.json"


def source(lock: dict) -> bytes:
    with urllib.request.urlopen(lock["url"], timeout=60) as reply:  # noqa: S310 - https, and pinned below
        data = reply.read(lock["size"] + 1)
    if len(data) != lock["size"] or hashlib.sha256(data).hexdigest() != lock["sha256"]:
        raise ValueError(f"{lock['url']} is not the pinned archive")
    return data


def build(program: Path, licence: Path) -> None:
    """Write the one program and its licence text."""
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="sc-quickjs-") as temp:
        archive = Path(temp) / "source.tar.xz"
        archive.write_bytes(source(lock))
        with tarfile.open(archive) as files:
            files.extractall(temp, filter="data")
        folder = Path(temp) / f"quickjs-{lock['version']}"
        name, options = "qjs", ["CONFIG_LTO="]
        env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8", "HOME": temp}
        if sys.platform == "win32":  # MSYS2's own make and compiler; no DLL of theirs is needed afterwards
            name, options, env = "qjs.exe", ["CONFIG_WIN32=y", "CROSS_PREFIX=", "LDFLAGS=-static", *options], dict(os.environ)
        subprocess.run([shutil.which("make") or "make", f"-j{os.cpu_count() or 1}", *options, name], cwd=folder, env=env,
                       check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, timeout=900)
        subprocess.run(["strip", name], cwd=folder, env=env, check=True, timeout=60)
        shutil.copyfile(folder / name, program)
        shutil.copyfile(folder / "LICENSE", licence)
    program.chmod(0o755)


if __name__ == "__main__":
    target = Path(sys.argv[1])
    target.mkdir(parents=True, exist_ok=True)
    build(target / ("qjs.exe" if sys.platform == "win32" else "qjs"), target / "LICENSE")
