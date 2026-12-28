"""Pass cache keyed by (test blob SHA, dependency blob SHAs) (#2314).

A test file is rerun only when it or any file it can import changed. Only
passes are stored: a red result is never reused, and any edit anywhere in the
test's import closure (or the interpreter version / conftest) changes the key.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from importlib import metadata
import json
import os
import platform
import re
import subprocess
from pathlib import Path
import sys
from typing import Callable

import impact_select as imp

VERSION = 5  # invalidate exit-code-only ship pass records as well as old batch records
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
    paths = sorted(set(CONFIG_FILES) | set(imp.SHARED_TEST_DATA)
                   | {p.name for p in root.glob("requirements*.txt")})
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
    if idx.always_owed(test):  # it observes files it never imports: any edit is a new run
        if not hasattr(idx, "_result_cache_tree_key"):
            idx._result_cache_tree_key = _hash_paths(context, idx, set(idx.records))
        return idx._result_cache_tree_key
    # The shared fixture closure is transitively closed. For a test already
    # inside it, the old union is exactly shared, including the test itself.
    # Reuse only that identical fingerprint, not another test's pass verdict.
    if test in idx.shared:
        if not hasattr(idx, "_result_cache_shared_key"):
            idx._result_cache_shared_key = _hash_paths(context, idx, idx.shared)
        return idx._result_cache_shared_key
    return _hash_paths(context, idx, {test} | idx.dependencies(test) | idx.shared)


def _hash_paths(context: str, idx: imp.Index, paths: set[str]) -> str:
    h = hashlib.sha256(context.encode())
    for rel in sorted(paths):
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


@dataclass(frozen=True)
class HostedObservation:
    """One case outcome from an authenticated hosted artifact (not a local pass)."""

    case: str
    input_key: str
    environment_key: str
    selector_key: str
    source_sha: str
    run_id: int
    attempt: int
    artifact_sha256: str
    completed_at: int  # trusted UTC epoch seconds from the run service
    outcome: str
    complete: bool

    def valid(self) -> bool:
        return (
            isinstance(self.case, str) and 0 < len(self.case) <= 4096
            and all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
                    for value in (self.input_key, self.environment_key, self.selector_key,
                                  self.artifact_sha256))
            and isinstance(self.source_sha, str)
            and re.fullmatch(r"[0-9a-f]{40}", self.source_sha) is not None
            and all(type(value) is int and value > 0
                    for value in (self.run_id, self.attempt, self.completed_at))
            and self.outcome in ("passed", "failed", "error", "skipped", "xfail", "incomplete")
            and type(self.complete) is bool
        )


def reusable_hosted_observation(
    observations: list[HostedObservation], *, case: str, input_key: str,
    environment_key: str, selector_key: str, now: int,
    verify: Callable[[HostedObservation], bool],
    max_age: int = 7 * 24 * 60 * 60,
) -> HostedObservation | None:
    """Resolve candidate evidence, never grant a qualification verdict.

    The caller MUST supply an authenticated, complete history for this case
    and environment, including later red/incomplete attempts, and verify
    each matching row against the trusted run service and original artifact.
    The verifier must also prove repository/workflow authority, ancestry,
    exact case collection/completion and input identity. A local cache or
    artifact's self-asserted fields alone cannot establish any of these.
    Until a trusted history loader exists this helper must not schedule skips.
    """
    if (type(now) is not int or type(max_age) is not int
            or not 0 < max_age <= 7 * 24 * 60 * 60
            or len(observations) > 100_000):
        return None
    relevant = []
    try:
        for row in observations:
            if not isinstance(row, HostedObservation) or not row.valid():
                return None
            if (row.case, row.environment_key, row.selector_key) != (
                    case, environment_key, selector_key):
                continue
            # Authenticate negative outcomes too; an unverifiable later row
            # must not silently expose an older success.
            if row.completed_at > now or verify(row) is not True:
                return None
            relevant.append(row)
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if not relevant:
        return None
    # Completion time, run and attempt are server-authenticated, not local
    # receipt insertion order. Ambiguous records at the latest identity miss.
    def order(row: HostedObservation) -> tuple[int, int, int]:
        return row.completed_at, row.run_id, row.attempt

    latest = max(relevant, key=order)
    if any(order(row) == order(latest) and row != latest for row in relevant):
        return None
    if (latest.input_key != input_key or latest.outcome != "passed"
            or not latest.complete or now - latest.completed_at > max_age):
        return None
    return latest


def read_hosted_case_receipt(raw: bytes, *, receipt_sha256: str,
                             expected_cases: set[str]) -> dict[str, str] | None:
    """Validate a collected-case receipt against independently established inputs.

    The caller supplies the authenticated receipt digest and complete expected
    collection, not values extracted from the same untrusted receipt. Return
    outcomes only, not trusted observations or authority to skip. The hosted
    ingester still must verify run/attempt, archive, JUnit and execution context.
    """
    if (not isinstance(raw, bytes) or len(raw) > 32 * 1024 * 1024
            or not isinstance(receipt_sha256, str)
            or hashlib.sha256(raw).hexdigest() != receipt_sha256
            or not isinstance(expected_cases, set)
            or not 0 < len(expected_cases) <= 100_000
            or any(not isinstance(case, str) or not 0 < len(case) <= 4096
                   for case in expected_cases)):
        return None

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate receipt key")
            result[key] = value
        return result

    try:
        data = json.loads(raw, object_pairs_hook=unique_object)
        if not isinstance(data, dict) or data.get("version") != 1:
            return None
        receipt = data["case_receipt"]
        if (not isinstance(receipt, dict) or receipt.get("version") != 1
                or type(receipt.get("exitstatus")) is not int
                or receipt["exitstatus"] not in (0, 1)):
            return None
        collected, phases = receipt["collected"], receipt["phases"]
        if (not isinstance(collected, list) or len(collected) != len(expected_cases)
                or set(collected) != expected_cases or not isinstance(phases, dict)
                or set(phases) != expected_cases):
            return None
        outcomes = {}
        for case, reports in phases.items():
            if (not isinstance(reports, list) or len(reports) > 3
                    or any(not isinstance(report, list) or len(report) != 2
                           or report[0] not in ("setup", "call", "teardown")
                           or report[1] not in ("passed", "failed", "skipped", "xfail-or-xpass")
                           for report in reports)):
                return None
            stages = [report[0] for report in reports]
            if stages not in ([], ["setup"], ["setup", "call"],
                              ["setup", "teardown"], ["setup", "call", "teardown"]):
                return None
            if reports == [["setup", "passed"], ["call", "passed"], ["teardown", "passed"]]:
                outcome = "passed"
            elif any(report[1] == "failed" for report in reports):
                outcome = "failed"
            elif any(report[1] == "xfail-or-xpass" for report in reports):
                outcome = "xfail"
            elif any(report[1] == "skipped" for report in reports):
                outcome = "skipped"
            else:
                outcome = "incomplete"
            outcomes[case] = outcome
        if receipt["exitstatus"] == 0 and any(
                outcome in ("failed", "incomplete") for outcome in outcomes.values()):
            return None
        return outcomes
    except (ValueError, KeyError, TypeError, UnicodeError, RecursionError):
        return None
