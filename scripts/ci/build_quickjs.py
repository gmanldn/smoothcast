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
        env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8", "HOME": temp}
        subprocess.run(["make", f"-j{os.cpu_count() or 1}", "CONFIG_LTO=", "qjs"], cwd=folder, env=env, check=True,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, timeout=900)
        subprocess.run(["strip", "qjs"], cwd=folder, env=env, check=True, timeout=60)
        shutil.copyfile(folder / "qjs", program)
        shutil.copyfile(folder / "LICENSE", licence)
    program.chmod(0o755)
