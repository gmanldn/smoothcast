"""Pass cache keyed by (test blob SHA, dependency blob SHAs) (#2314).

A test file is rerun only when it or any file it can import changed. Only
passes are stored: a red result is never reused, and any edit anywhere in the
test's import closure (or the interpreter version / conftest) changes the key.
"""
from __future__ import annotations

import hashlib
from importlib import metadata
import json
import os
import platform
import re
import subprocess
from pathlib import Path
import sys

import impact_select as imp

VERSION = 4  # invalidate old exit-code-only pass records
CONFIG_FILES = ("pyproject.toml", "pytest.ini", ".pytest.ini", "setup.cfg", "tox.ini",
                "setup.py", "MANIFEST.in", "uv.lock", "poetry.lock", "Pipfile.lock")
TEST_ENV = ("PYTEST_ADDOPTS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTEST_PLUGINS",
            "SMOOTHCAST_TEST_CONTEXT", "SMOOTHCAST_TEST_ALLOW_LAN",
            "SMOOTHCAST_TEST_ALLOW_GUI", "PYTHONHASHSEED")


def context_fingerprint(root: Path) -> str:
    """Read one local execution context; no network or credential discovery."""
    h = hashlib.sha256()
    packages = sorted((str(d.metadata["Name"]), str(d.version))
                      for d in metadata.distributions())
    h.update(json.dumps([VERSION, sys.version, sys.implementation.cache_tag,
                         sys.platform, platform.machine(), packages,
                         [(name, os.environ.get(name)) for name in TEST_ENV]],
                        separators=(",", ":")).encode())
    paths = sorted(set(CONFIG_FILES) | {p.name for p in root.glob("requirements*.txt")})
    for rel in paths:
        path = root / rel
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except FileNotFoundError:
            digest = "absent"
        h.update(json.dumps([rel, digest]).encode())
    return h.hexdigest()



def hosted_repository_fingerprint(idx: imp.Index, *, include_indexed: bool = True) -> str | None:
    """Supplemental input identity for a clean, immutable hosted checkout.

    Hash every tracked path and mode (collection topology), plus the blob
    identity of every file outside the Python index. By default also hash
    every indexed file: only separately proven dependency completeness may
    opt into the narrower fingerprint. Verify the index and actual working
    bytes against the exact Git tree. Unknown input identity is a miss.
    This is NOT a complete reuse key or permission to skip a test: dynamic
    dependencies, execution environment and positive receipts need separate
    proof. Ignored/generated runtime inputs are not represented by this hash.
    """
    if idx.broken:
        return None

    def git(*args: str) -> bytes:
        return subprocess.run(
            ["git", *args], cwd=idx.root, capture_output=True, check=True,
            timeout=30,
        ).stdout

    try:
        root = Path(os.fsdecode(git("rev-parse", "--show-toplevel").rstrip(b"\r\n")))
        if root.resolve() != idx.root.resolve():
            return None
        status_args = ("status", "--porcelain=v1", "-z", "--untracked-files=all")
        head = git("rev-parse", "HEAD").strip()
        if not re.fullmatch(rb"[0-9a-f]{40}", head) or git(*status_args):
            return None
        # Reject assume-unchanged and skip-worktree entries: status alone
        # cannot establish that these working files match their tree.
        flags = git("ls-files", "-v", "-z").split(b"\0")
        if any(not entry.startswith(b"H ") for entry in flags if entry):
            return None
        raw = git("ls-tree", "-r", "-z", "--full-tree", head.decode("ascii"))
        if not raw.endswith(b"\0"):
            return None
        indexed = set(idx.records)
        seen: set[str] = set()
        rows = []
        for entry in raw[:-1].split(b"\0"):
            metadata, name = entry.split(b"\t", 1)
            mode, kind, blob = metadata.split(b" ")
            if (mode not in (b"100644", b"100755") or kind != b"blob"
                    or not re.fullmatch(rb"[0-9a-f]{40}", blob)):
                return None  # symlinks, submodules or unknown object identity
            rel = os.fsdecode(name)
            path = idx.root / rel
            if rel in seen or path.is_symlink() or not path.is_file():
                return None
            seen.add(rel)
            expected = blob.decode("ascii")
            # Git status can report clean for transformed checkout bytes
            # (CRLF, clean filters) or a stale stat cache. Verify raw bytes
            # even for indexed files, not just the supplied index snapshot.
            if imp.blob_sha(path) != expected:
                return None
            if rel in indexed and idx.blob_of(rel) != expected:
                return None
            content = expected if include_indexed or rel not in indexed else None
            rows.append((rel, mode.decode("ascii"), content))
        if not indexed <= seen or git("rev-parse", "HEAD").strip() != head or git(*status_args):
            return None
        payload = json.dumps(["hosted-repository-v2", include_indexed, sorted(rows)],
                             separators=(",", ":"))
        return hashlib.sha256(payload.encode()).hexdigest()
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, UnicodeError):
        return None


def key_for(test: str, idx: imp.Index) -> str | None:
    if idx.broken or test not in idx.tests:
        return None  # incomplete graphs cannot establish a reusable pass
    # Index is a snapshot; compute global context once, not for every test.
    if not hasattr(idx, "_result_cache_context"):
        try:
            idx._result_cache_context = context_fingerprint(idx.root)
        except (OSError, ValueError, TypeError, KeyError, UnicodeError):
            idx._result_cache_context = None
    context = idx._result_cache_context
    if context is None:
        return None
    h = hashlib.sha256(context.encode())
    # Include fixture helpers as well as conftest itself; deduplicate paths.
    for rel in sorted({test} | idx.dependencies(test) | idx.shared):
        h.update(f"|{rel}={idx.blob_of(rel)}".encode())
    return h.hexdigest()


class ResultCache:
    def __init__(self, path: Path | None):
        self.path = path
        self.passed: dict[str, str] = {}  # test -> key at its last pass
        if path is not None:
            try:
                data = json.loads(path.read_text())
                if data.get("version") == VERSION:
                    self.passed = dict(data["passed"])
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass

    def hit(self, test: str, idx: imp.Index) -> bool:
        key = key_for(test, idx)
        return key is not None and self.passed.get(test) == key

    def record(self, test: str, idx: imp.Index, passed: bool) -> None:
        key = key_for(test, idx) if passed else None
        if key is not None:
            self.passed[test] = key
        else:
            self.passed.pop(test, None)

    def save(self) -> None:
        if self.path is None:
            return
        try:
            tmp = self.path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"version": VERSION, "passed": self.passed}))
            os.replace(tmp, self.path)
        except OSError:
            pass
