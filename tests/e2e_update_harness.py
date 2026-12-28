"""Hermetic simulated install/update harness (#3022, epic #3003; Refs #2985, #3002).

Nothing here touches the network, a real home directory or a real install:

* ``FakeRelease`` replaces the updater's single network door (``managed_fetch.default_open``). It
  serves the develop tip, commit metadata, paged commit lists, archives and a (deliberately huge)
  compare answer, with fault injection: HTTP 429/5xx, timeouts, offline, oversized answers,
  truncated or corrupt archives, a mid-stream connection reset and a wrong-commit answer.
* ``build_install`` makes a fake managed installation (``releases/<sha>`` + ``active.json``) in a
  temp dir; ``Killed`` plus the activation ``hook`` simulates a hard kill at any step.
* ``guard_world`` blocks real sockets, points HOME/XDG at temp dirs and routes the git fallback of
  ``stage_installed`` to a recorded failure so the "no git, no network" path is the only path.
"""
from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import socket
import sys
import tarfile
import urllib.error
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
sys.path.insert(0, str(ROOT / "src"))
import managed_activation
import managed_fetch
import managed_generations

DATE = "2026-12-03T09:00:00Z"
FILES = {
    "sc.py": b"print('smoothcast')\n",
    "setup/bootstrap.py": b"# bootstrap\n",
    "setup/auto_update.py": b"# installed updater\n",
    "src/cast_control.py": b"print('app')\n",
    "src/version.py": b"MAJOR = 1\nMINOR = 2\nPATCH = 3\n",
}


class Killed(BaseException):
    """A simulated SIGKILL: not an ``Exception``, so no ``except Exception`` cleanup may swallow it."""


def make_history(count: int, seed: str = "main") -> list[str]:
    """``count`` distinct 40-hex commit ids, oldest first (index -1 is the tip)."""
    return [hashlib.sha1(f"{seed}-{i}".encode()).hexdigest() for i in range(count)]


def tarball(sha: str, files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"smoothcast-{sha}/{name}")
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class _Response(io.BytesIO):
    def __init__(self, data: bytes, *, reset_after: int | None = None, exc=None):
        super().__init__(data)
        self.headers: dict[str, str] = {}
        self.status = 200
        # a reset always lands mid-body, even when the fake archive is smaller than the requested offset
        self._reset_after = None if reset_after is None else min(reset_after, max(len(data) // 2, 1))
        self._exc = exc or ConnectionResetError(errno.ECONNRESET, "connection reset by peer")

    def read(self, size: int = -1) -> bytes:
        if self._reset_after is not None and self.tell() >= self._reset_after:
            raise self._exc
        if self._reset_after is not None:
            size = min(size if size >= 0 else self._reset_after, self._reset_after - self.tell())
        return super().read(size)

    def read1(self, size: int = -1) -> bytes:       # the archive reader prefers read1; faults must apply to it too
        return self.read(size)


class FakeRelease:
    """The two official hosts (API + codeload) as one injectable opener."""

    def __init__(self, history: list[str], *, files: dict[str, bytes] | None = None):
        self.history = list(history)            # oldest -> newest; newest is the develop tip
        self.files = files or FILES
        self.requests: list[str] = []
        self.sizes: list[int] = []              # byte size of every answer served
        self._faults: list[dict] = []

    @property
    def tip(self) -> str:
        return self.history[-1]

    # -- fault injection --------------------------------------------------------------------
    def fail(self, route: str, kind: str, *, times: int | None = None, **options) -> None:
        """``route``: substring of the URL ('commits/', 'tar.gz/', 'compare', '' = everything).

        ``kind``: offline | 429 | 500 | 503 | timeout | oversize | truncate | corrupt | reset |
        wrong_commit | garbage.  ``times`` limits how often it fires (None = always).
        """
        self._faults.append({"route": route, "kind": kind, "left": times, **options})

    def clear_faults(self) -> None:
        self._faults.clear()

    def _fault(self, url: str) -> dict | None:
        for fault in self._faults:
            if fault["route"] in url and fault["left"] != 0:
                if fault["left"] is not None:
                    fault["left"] -= 1
                return fault
        return None

    # -- the opener -------------------------------------------------------------------------
    def __call__(self, request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else request
        self.requests.append(url)
        assert url.split("/")[2] in managed_fetch.HOSTS, f"unexpected host in {url}"
        fault = self._fault(url)
        if fault:
            kind = fault["kind"]
            if kind == "offline":
                raise urllib.error.URLError(socket.gaierror(-2, "Name or service not known"))
            if kind == "timeout":
                raise socket.timeout("timed out")
            if kind.isdigit():
                raise urllib.error.HTTPError(url, int(kind), "injected", {}, None)
        body = self._route(url, fault)
        self.sizes.append(len(body))
        reset = fault.get("after") if fault and fault["kind"] == "reset" else None
        return _Response(body, reset_after=reset, exc=fault.get("exc") if fault else None)

    def _route(self, url: str, fault: dict | None) -> bytes:
        kind = fault["kind"] if fault else ""
        parts = urlsplit(url)
        tail = parts.path.split(f"{managed_fetch.REPO}/", 1)[1]
        query = parse_qs(parts.query)
        if kind == "oversize":
            return b'{"pad": "' + b"x" * fault.get("size", managed_fetch.MAX_PAGE_JSON + 1024) + b'"}'
        if kind == "garbage":
            return b"<html>captive portal</html>"
        if tail == "commits/develop":
            return self._json({"sha": self.tip})
        if tail == "commits":
            return self._page(query)
        if tail.startswith("compare/"):          # the unbounded answer the walker must never ask for
            return self._json({"files": [{"filename": f"f{i}"} for i in range(50_000)]})
        if tail.startswith("commits/"):
            sha = tail.split("/")[1]
            if kind == "wrong_commit":
                sha = self.history[0]
            return self._json({"sha": sha, "commit": {"committer": {"date": DATE}}})
        if tail.startswith("tar.gz/"):
            sha = tail.split("/")[1]
            data = tarball(sha, self.files_for(sha))
            if kind == "truncate":
                return data[: len(data) // 2]
            if kind == "corrupt":
                return data[:-12] + bytes(b ^ 0xFF for b in data[-12:])     # wrong gzip CRC/size
            return data
        raise AssertionError(f"fake release has no route for {url}")

    def files_for(self, sha: str) -> dict[str, bytes]:
        return {**self.files, "src/version.py": f"MAJOR = 1\nMINOR = 2\nPATCH = {self.history.index(sha)}\n".encode()
                if sha in self.history else self.files["src/version.py"]}

    def _page(self, query: dict) -> bytes:
        start = query["sha"][0]
        per_page = int(query.get("per_page", ["30"])[0])
        page = int(query.get("page", ["1"])[0])
        if start not in self.history:
            return self._json([])
        newest_first = self.history[: self.history.index(start) + 1][::-1]
        chunk = newest_first[(page - 1) * per_page: page * per_page]
        return self._json([{"sha": sha} for sha in chunk])

    @staticmethod
    def _json(data) -> bytes:
        return json.dumps(data).encode()

    def compare_requests(self) -> list[str]:
        return [u for u in self.requests if "/compare/" in u]


# ---- fake installation ----------------------------------------------------------------------

def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stage_generation(root: Path, sha: str, files: dict[str, bytes], scratch: Path) -> Path:
    """A managed generation from known-good bytes, independent of the updater under test."""
    source = scratch / f"gen-src-{sha[:6]}"
    for name, data in files.items():
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_bytes(data)
    manifest = {n: {"size": len(d), "sha256": _digest(d)} for n, d in files.items()}
    return managed_generations.stage_local_snapshot(root, source, sha, manifest,
                                                    commit_date="2026-12-03 090000")


def build_install(base: Path, running: str, files: dict[str, bytes] | None = None):
    """A fake managed install running ``running``; returns ``(root, runtime)``."""
    root = base / "installed"
    root.mkdir(mode=0o700)
    (root / ".venv/bin").mkdir(parents=True)
    runtime = root / ".venv/bin/python"
    runtime.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    runtime.chmod(0o755)
    (root / "setup").mkdir()
    (root / "setup/auto_update.py").write_text("# installed updater\n", encoding="utf-8")
    (root / "src").mkdir()
    stage_generation(root, running, files or FILES, base)
    txn = managed_activation.activate(root, running, probe=lambda _r: True, runtime=runtime)
    managed_activation.acknowledge(root, txn, running)
    return root, runtime


def tree_digest(path: Path) -> str:
    """Stable hash of every file name, mode and byte below ``path`` (dirs included, symlinks not followed)."""
    digest = hashlib.sha256()
    for item in sorted(Path(path).rglob("*")):
        digest.update(str(item.relative_to(path)).encode())
        if item.is_symlink():
            digest.update(os.readlink(item).encode())
        elif item.is_file():
            digest.update(f"{item.stat().st_mode:o}".encode() + item.read_bytes())
    return digest.hexdigest()


def crash_at(step: str):
    """An activation ``hook`` that hard-kills the process at ``step``."""
    def hook(name: str) -> None:
        if name == step:
            raise Killed(step)
    return hook


def record_steps(sink: list[str]):
    return sink.append


def no_space(*_args, **_kwargs):
    raise OSError(errno.ENOSPC, "No space left on device")
