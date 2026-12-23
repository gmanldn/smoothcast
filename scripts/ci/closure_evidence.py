"""Bounded, fail-closed review of exact-run pytest JUnit artifacts.

A green workflow is necessary but not sufficient: every named acceptance
selector must actually match a passing case on each declared platform.
"""
from __future__ import annotations

import fnmatch
import functools
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

PLATFORMS = {"linux": "ubuntu-24.04", "macos": "macos-15", "windows": "windows-2025"}
MAX_XML = 32 * 1024 * 1024
MAX_SELECTORS = 32
MAX_CASES = 100_000
_SHA = re.compile(r"[0-9a-f]{40}")
_FILE = re.compile(r"tests/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\.py")


# Opt-in browser journeys (#3595). The portable lanes always skip them, so a selector
# naming one is proved only when the receipt scopes it to ``linux:``, against the JUnit
# that qualify-test's browser-journeys job uploads for the same run.
BROWSER = "browser"
BROWSER_JOB = "Browser journeys (release evidence)"
# Historical qualification receipts retain their original job name. These lanes
# do not independently decide portable ticket evidence; strict staging separately
# requires a successful promotion job and strict verdict.
STAGING_ADVISORIES = frozenset({"Close verified tickets (advisory)", BROWSER_JOB,
                                "Browser journeys (advisory evidence)",
                                *(f"Browser shard ({index})" for index in range(1, 5)),
                                "Early portable rejection proof", "Dispatch recovery for definitively red candidate",
                                "Strict release qualification verdict",
                                "Queue newest develop after qualification"})
BROWSER_XML = "browser-journeys.xml"
BROWSER_IDENTITY = "browser-identity.txt"


class SnapshotReports(dict):
    """Parsed reports from one exact qualification attempt, including lazy browser evidence."""

    def __init__(self, attempt: int, *, repository: str, sha: str, run_id: int):
        super().__init__()
        if (not isinstance(repository, str)
                or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)
                or not isinstance(sha, str) or not _SHA.fullmatch(sha)
                or type(run_id) is not int or run_id <= 0
                or type(attempt) is not int or attempt <= 0):
            raise EvidenceError("invalid snapshot report identity")
        self._identity = (repository, sha, run_id, attempt)

    @property
    def attempt(self) -> int:
        return self._identity[3]

    def require_identity(self, repository: str, sha: str, run_id: int, attempt: int) -> None:
        if (type(run_id) is not int or type(attempt) is not int
                or self._identity != (repository, sha, run_id, attempt)):
            raise EvidenceError("mismatched snapshot report identity (repository, SHA, run or attempt)")


@functools.lru_cache(maxsize=1)
def _browser_suites() -> tuple[str, ...]:
    """The gate's own file list (scripts/ci/major_browser_smoke.py), never a copy."""
    path = Path(__file__).with_name("major_browser_smoke.py")
    spec = importlib.util.spec_from_file_location("_sc_major_browser_smoke", path)
    if spec is None or spec.loader is None:
        raise EvidenceError("browser journey list unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # its dataclasses resolve their module through sys.modules
    spec.loader.exec_module(module)
    return (module.JOURNEYS, *module.EXISTING_BROWSER_SUITES)


def is_browser_journey(module: str) -> bool:
    """*module* as ``selectors`` reports it (dotted); True for an opt-in browser suite."""
    file = module.replace(".", "/") + ".py"
    return any(fnmatch.fnmatchcase(file, pattern) for pattern in _browser_suites())


class EvidenceError(RuntimeError):
    """Required evidence is missing, ambiguous or not passing."""


def qualification_branch(branch: object, sha: str) -> bool:
    """Refs whose qualify-test runs may prove closure of *sha* (#8686).

    ``develop``, or the ``candidate/<x.y.z>-<sha12>`` snapshot ref named for exactly
    that commit (``settled_candidate.branch_name``). Callers still match the full SHA.
    """
    return branch == "develop" or (
        isinstance(branch, str) and _SHA.fullmatch(sha) is not None
        and re.fullmatch(rf"candidate/[0-9]+\.[0-9]+\.[0-9]+-{sha[:12]}", branch) is not None)


def selectors(text: str) -> list[tuple[tuple[str, ...], str, tuple[str, ...]]]:
    """Whitespace-separated pytest paths/node IDs; optional linux:/macos:/windows:.

    A bare path requires all reported cases from that module to pass.
    An unparameterized node ID matches all its parameterized cases.
    A quoted parameterized node ID matches the exact case.
    """
    try:
        tokens = shlex.split(text)
    except ValueError as exc:
        raise EvidenceError("invalid quoted test selector") from exc
    if not 0 < len(tokens) <= MAX_SELECTORS or len(text) > 4096:
        raise EvidenceError("expected 1-32 named test selectors (at most 4096 characters)")
    result = []
    for token in tokens:
        if "," in re.sub(r"\[[^\]]*\]", "", token):
            raise EvidenceError("separate test selectors with spaces or repeated --tests, not commas")
        prefix, sep, rest = token.partition(":")
        if sep and prefix in PLATFORMS:
            platforms, token = (prefix,), rest
        else:
            platforms = tuple(PLATFORMS)
        file, *parts = token.split("::", 1)
        node = tuple(parts[0].split("::")) if parts else ()
        if not _FILE.fullmatch(file) or any(not part or len(part) > 512 for part in node):
            raise EvidenceError("use tests/file.py[::Class::test_name], optionally prefixed by platform")
        result.append((platforms, file[:-3].replace("/", "."), node))
    return result


def load_report(path: Path) -> list[tuple[str, str, str]]:
    """Read only bounded XML; never print captured stdout/stderr or tracebacks."""
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_XML + 1)
        if len(raw) > MAX_XML or b"\0" in raw or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", raw, re.I):
            raise EvidenceError("oversized or unsafe JUnit document")
        root = ET.fromstring(raw)
    except (OSError, ET.ParseError) as exc:
        raise EvidenceError("missing or malformed JUnit report") from exc
    if root.tag not in {"testsuite", "testsuites"}:
        raise EvidenceError("unexpected JUnit root")
    cases = []
    for case in root.iter("testcase"):
        cls, name = case.get("classname"), case.get("name")
        if name and not cls:
            # A module-level skip or collection error is reported with no classname; keep
            # it under its module so a required module that was skipped still fails the
            # check, instead of rejecting the whole report.
            cls, name = name, "<module>"
        if not cls or not name:
            raise EvidenceError("JUnit testcase has no identity")
        outcome = "passed"
        for tag in ("failure", "error", "skipped"):
            if case.find(tag) is not None:
                outcome = tag
                break
        cases.append((cls, name, outcome))
        if len(cases) > MAX_CASES:
            raise EvidenceError("JUnit case budget exceeded")
    if not cases:
        raise EvidenceError("empty JUnit report")
    return cases


def check(reports: dict[str, list[tuple[str, str, str]]], required: str) -> str:
    """Return compact actual case counts, or raise on missing/skipped/red cases."""
    totals = {}
    for platforms, module, node in selectors(required):
        journey = is_browser_journey(module)
        label = f"{module} {'::'.join(node)}"
        for platform in platforms:
            cls = ".".join((module, *node[:-1])) if node else module
            name = node[-1] if node else ""
            source = reports.get(platform, [])
            if journey and platforms == ("linux",):
                source = reports.get(BROWSER)
                if source is None:
                    raise EvidenceError(f"linux: no browser-journeys evidence for this run: {label} is an "
                                        f"opt-in browser journey proved only by the '{BROWSER_JOB}' job's "
                                        "exact-run artifact")
            matched = [
                (case_cls, case_name, status)
                for case_cls, case_name, status in source
                if ((case_cls == cls or case_cls.startswith(cls + ".")) if not node else case_cls == cls)
                and (not name or case_name == name or ("[" not in name and case_name.startswith(name + "[")))
            ]
            if not matched:
                raise EvidenceError(f"{platform}: required selector missing: {module} {'::'.join(node)}")
            bad = sorted({status for _, _, status in matched if status != "passed"})
            if bad:
                why = f"{platform}: required selector has {'/'.join(bad)} cases: {label}"
                if "skipped" in bad:
                    why += "; a skipped case is never a pass"
                    if journey and platforms != ("linux",):
                        scoped = "linux:" + module.replace(".", "/") + ".py" + "".join("::" + p for p in node)
                        why += (f". It is an opt-in browser journey (SMOOTHCAST_BROWSER_SMOKE) that the portable "
                                f"lanes always skip: name it as {scoped} so the '{BROWSER_JOB}' job's "
                                "exact-run JUnit is checked")
                raise EvidenceError(why)
            identities = {(case_cls, case_name) for case_cls, case_name, _ in matched}
            if len(identities) != len(matched):
                raise EvidenceError(f"{platform}: ambiguous duplicate testcase identity")
            totals.setdefault(platform, set()).update(identities)
    return "; ".join(f"{platform}: {len(totals[platform])} required cases passed"
                     for platform in PLATFORMS if platform in totals)


MAX_ARCHIVE = MAX_XML + 1024 * 1024
CACHE_ENTRIES = 12
_DIGEST = re.compile(r"sha256:([0-9a-f]{64})")


def _artifact_index(repository, sha, run_id, run):
    """Fresh server-side identity, not a cached run verdict."""
    try:
        proc = run(["gh", "api", f"repos/{repository}/actions/runs/{run_id}/artifacts?per_page=100"],
                   capture_output=True, timeout=30, check=False)
        if proc.returncode:
            return None
        payload = json.loads(proc.stdout)
        entries = payload["artifacts"]
        if not isinstance(entries, list) or payload["total_count"] != len(entries) or len(entries) > 100:
            return None
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        return None
    result = {}
    for platform, runner in PLATFORMS.items():
        name = f"regressions-{sha}-{runner}"
        matches = [a for a in entries if isinstance(a, dict) and a.get("name") == name]
        if len(matches) != 1:
            raise EvidenceError(f"{platform}: missing or ambiguous exact-run artifact")
        artifact = matches[0]
        digest = _DIGEST.fullmatch(str(artifact.get("digest", "")))
        if digest is None:
            return None  # older artifact API: retain the original uncached download
        size, identity = artifact.get("size_in_bytes"), artifact.get("id")
        if (artifact.get("expired") is not False or type(identity) is not int or identity <= 0
                or type(size) is not int or not 0 < size <= MAX_ARCHIVE):
            raise EvidenceError(f"{platform}: invalid or expired artifact")
        run_meta = artifact.get("workflow_run")
        if run_meta is not None and (not isinstance(run_meta, dict)
                or run_meta.get("id") != run_id or run_meta.get("head_sha") != sha):
            raise EvidenceError(f"{platform}: artifact run identity mismatch")
        result[platform] = (identity, digest.group(1), size)
    return result


def _verified_bytes(path, digest, size):
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_ARCHIVE + 1)
    except OSError:
        return None
    return data if len(data) == size and hashlib.sha256(data).hexdigest() == digest else None


def _prune_cache(root):
    """Bound retained archives; a concurrent eviction simply causes a cache miss."""
    try:
        files = sorted(root.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files[CACHE_ENTRIES:]:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def _archive(repository, identity, digest, size, root, run):
    # Same OS-held slot locks as process budgeting, but a separate bounded
    # namespace. Sixteen buckets avoid a permanent lock directory for every SHA.
    from ci import process_budget

    path = root / f"{digest}.zip"
    bucket = root / "locks" / digest[0]
    try:
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        permit = process_budget.acquire(1, 100, bucket)
    except process_budget.BudgetWaitExceeded as exc:
        raise EvidenceError("exact artifact cache busy; retry") from exc
    except OSError as exc:
        raise EvidenceError("exact artifact cache unavailable") from exc
    with permit:
        data = _verified_bytes(path, digest, size)
        if data is not None:
            return data
        # Keep downloaded bytes out of process stdout and never expose them
        # before the server-advertised digest has been verified.
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=root, suffix=".part", delete=False) as stream:
                temp = Path(stream.name)
                proc = run(["gh", "api", f"repos/{repository}/actions/artifacts/{identity}/zip"],
                           stdout=stream, stderr=subprocess.PIPE, timeout=90, check=False)
            if proc.returncode:
                raise EvidenceError("exact artifact download failed")
            data = _verified_bytes(temp, digest, size)
            if data is None:
                raise EvidenceError("exact artifact digest/size mismatch")
            os.replace(temp, path)
            _prune_cache(root)
            return data
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise EvidenceError("exact artifact cache unavailable") from exc
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)


def _cached_reports(repository, sha, run_id, root, run):
    index = _artifact_index(repository, sha, run_id, run)
    if index is None:
        return None
    result = {}
    with tempfile.TemporaryDirectory(prefix="sc-closure-cache-") as scratch:
        for platform, (identity, digest, size) in index.items():
            data = _archive(repository, identity, digest, size, root, run)
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    entries = [entry for entry in archive.infolist()
                               if entry.filename == "regression-results.xml"]
                    if len(entries) != 1 or entries[0].file_size > MAX_XML:
                        raise EvidenceError("missing, ambiguous or oversized regression XML")
                    with archive.open(entries[0]) as stream:
                        raw = stream.read(MAX_XML + 1)
                    if len(raw) > MAX_XML:
                        raise EvidenceError("oversized regression XML")
            except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
                raise EvidenceError("invalid regression archive") from exc
            path = Path(scratch) / f"{platform}.xml"
            path.write_bytes(raw)
            result[platform] = load_report(path)
    # A concurrent rerun can replace artifact names; do not use the old set.
    if _artifact_index(repository, sha, run_id, run) != index:
        raise EvidenceError("exact-run artifact identities changed during review")
    return result


def require_browser_identity(path: Path, sha: str, run_id: int, attempt: int) -> None:
    """Reject a missing or stale aggregate receipt even if its XML passes."""
    try:
        if (not path.is_file() or path.is_symlink() or path.stat().st_size > 128
                or path.read_text(encoding="ascii").strip() != f"{sha} {run_id} {attempt}"):
            raise EvidenceError("browser aggregate identity mismatch")
    except (OSError, UnicodeError) as exc:
        raise EvidenceError("browser aggregate identity unavailable") from exc


def _browser_attempt(repository: str, sha: str, run_id: int, run) -> int:
    endpoint = f"repos/{repository}/actions/runs/{run_id}"
    try:
        proc = run(["gh", "api", endpoint], capture_output=True, timeout=30, check=False)
        if proc.returncode:
            raise EvidenceError("browser run metadata unavailable")
        row = json.loads(proc.stdout)
        attempt = row.get("run_attempt")
        if (row.get("id") != run_id or row.get("head_sha") != sha
                or not qualification_branch(row.get("head_branch"), sha)
                or not str(row.get("path")).endswith(".github/workflows/qualify-test.yml")
                or type(attempt) is not int or attempt <= 0):
            raise EvidenceError("browser run identity mismatch")
        return attempt
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError, TypeError) as exc:
        raise EvidenceError("browser run metadata unavailable") from exc


def add_browser_report(reports: dict, repository: str, sha: str, run_id: int, required: str, *,
                       run=subprocess.run) -> None:
    """Fetch the run's browser-journeys JUnit once, only if *required* names a linux: journey.

    A missing or unreadable artifact is recorded as None, so ``check`` refuses with the
    reason instead of trying again per ticket. It never replaces a portable report.
    """
    if isinstance(reports, SnapshotReports):
        reports.require_identity(repository, sha, run_id, reports.attempt)
    if BROWSER in reports or not any(platforms == ("linux",) and is_browser_journey(module)
                                     for platforms, module, _node in selectors(required)):
        return
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) or not _SHA.fullmatch(sha) \
            or type(run_id) is not int or run_id <= 0:
        raise EvidenceError("invalid exact run identity")
    reports[BROWSER] = None
    with tempfile.TemporaryDirectory(prefix="sc-closure-browser-") as scratch:
        try:
            attempt = _browser_attempt(repository, sha, run_id, run)
            if isinstance(reports, SnapshotReports) and attempt != reports.attempt:
                raise EvidenceError("browser attempt differs from portable snapshot")
            proc = run(["gh", "run", "download", str(run_id), "--repo", repository,
                        "--name", f"browser-journeys-{sha}", "--dir", scratch],
                       capture_output=True, timeout=90, check=False)
            if proc.returncode:
                return
            require_browser_identity(Path(scratch) / BROWSER_IDENTITY, sha, run_id, attempt)
            parsed = load_report(Path(scratch) / BROWSER_XML)
            if _browser_attempt(repository, sha, run_id, run) != attempt:
                raise EvidenceError("browser attempt changed during download")
            reports[BROWSER] = parsed
        except (OSError, subprocess.TimeoutExpired, EvidenceError):
            return


def fetch_reports(repository: str, sha: str, run_id: int, *, run=subprocess.run, cache_dir=None):
    """Download once into a private scratch directory from the selected run.

    All three exact-SHA artifacts must exist. Cached archives are reused only
    after fresh artifact identity and digest verification; never cache a verdict.
    The caller independently validates run qualification.
    """
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise EvidenceError("invalid repository")
    if not _SHA.fullmatch(sha) or type(run_id) is not int or run_id <= 0:
        raise EvidenceError("invalid exact run identity")
    # Injected transports retain the original download seam unless a cache
    # directory is supplied explicitly.
    if cache_dir is not None or run is subprocess.run:
        root = Path(cache_dir) if cache_dir is not None else Path.home() / ".cache" / "smoothcast" / "qualification-evidence"
        cached = _cached_reports(repository, sha, run_id, root, run)
        if cached is not None:
            return cached
    with tempfile.TemporaryDirectory(prefix="sc-closure-") as scratch:
        result = {}
        for platform, runner in PLATFORMS.items():
            name = f"regressions-{sha}-{runner}"
            destination = Path(scratch) / platform
            destination.mkdir()
            try:
                proc = run(["gh", "run", "download", str(run_id), "--repo", repository,
                            "--name", name, "--dir", str(destination)],
                           capture_output=True, timeout=90, check=False)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise EvidenceError(f"{platform}: artifact download unavailable") from exc
            if proc.returncode:
                raise EvidenceError(f"{platform}: exact-run artifact unavailable")
            result[platform] = load_report(destination / "regression-results.xml")
        return result



def fetch_snapshot_reports(repository: str, sha: str, run_id: int, *, run=subprocess.run):
    """Retain each completed platform independently for ticket acceptance only.

    Interrupted suites may emit deceptively green partial XML. Require the
    ordinary pytest exit receipt to agree with the exact run's job conclusion.
    Missing evidence is omitted, never counted as passing. Strict release
    qualification and the ordinary full-report reader remain unchanged.
    """
    if (not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)
            or not _SHA.fullmatch(sha) or type(run_id) is not int or run_id <= 0):
        raise EvidenceError("invalid exact run identity")
    endpoint = f"repos/{repository}/actions/runs/{run_id}"
    try:
        meta = run(["gh", "api", endpoint], capture_output=True, timeout=30, check=False)
        if meta.returncode:
            raise EvidenceError("snapshot metadata unavailable")
        identity = json.loads(meta.stdout)
        attempt = identity.get("run_attempt")
        if type(attempt) is not int or attempt <= 0:
            raise EvidenceError("snapshot attempt identity unavailable")
        jobs = run(["gh", "api", endpoint + f"/attempts/{attempt}/jobs?per_page=100"],
                   capture_output=True, timeout=30, check=False)
        if jobs.returncode:
            raise EvidenceError("snapshot jobs unavailable")
        payload = json.loads(jobs.stdout)
        rows = payload["jobs"]
        if (identity["id"] != run_id or identity["head_sha"] != sha
                or not qualification_branch(identity["head_branch"], sha)
                or identity.get("event") not in ("push", "schedule", "workflow_dispatch")
                or not str(identity["path"]).endswith(".github/workflows/qualify-test.yml")
                or not isinstance(rows, list) or len(rows) >= 100
                or payload["total_count"] != len(rows)):
            raise EvidenceError("snapshot identity or job list mismatch")
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise EvidenceError("snapshot metadata unavailable") from exc
    by_name = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise EvidenceError("invalid snapshot job")
        if row["name"] in by_name:
            raise EvidenceError("ambiguous snapshot job")
        by_name[row["name"]] = (row.get("status"), row.get("conclusion"))
    result = SnapshotReports(attempt, repository=repository, sha=sha, run_id=run_id)
    # The browser aggregate is usable only if every shard completed normally;
    # add_browser_report will still require the complete combined artifact.
    browser_states = [by_name.get(f"Browser shard ({i})") for i in range(1, 9)]
    complete = {("completed", "success"), ("completed", "failure")}
    if (by_name.get(BROWSER_JOB) not in complete
            or any(state not in complete for state in browser_states)):
        result[BROWSER] = None
    with tempfile.TemporaryDirectory(prefix="sc-snapshot-") as scratch:
        for platform, runner in PLATFORMS.items():
            state = by_name.get(f"Regressions / Regression suite ({runner})")
            if platform == "macos":
                advisory = by_name.get("Regressions / Native macOS advisory (2.7.0)")
                if advisory is not None:
                    # Only independent positive ticket evidence, never a
                    # required native release verdict. A continued-on-error
                    # success alone proves nothing: the receipt and XML below
                    # must establish an actual successful suite.
                    if state is not None or advisory != ("completed", "success"):
                        continue
                    state = advisory
            if state not in complete:
                continue
            expected = "0" if state[1] == "success" else "1"
            destination = Path(scratch) / platform
            destination.mkdir()
            try:
                proc = run(["gh", "run", "download", str(run_id), "--repo", repository,
                            "--name", f"regressions-{sha}-{runner}", "--dir", str(destination)],
                           capture_output=True, timeout=90, check=False)
                receipt = destination / "regression-exit.txt"
                provenance = destination / "regression-identity.txt"
                if (proc.returncode or not provenance.is_file() or provenance.is_symlink()
                        or provenance.stat().st_size > 128
                        or provenance.read_text(encoding="ascii").strip() != f"{sha} {run_id} {attempt}"
                        or not receipt.is_file() or receipt.is_symlink()
                        or receipt.stat().st_size > 16
                        or receipt.read_text(encoding="ascii").strip() != expected):
                    continue
                report = load_report(destination / "regression-results.xml")
                if any(case[2] in ("failure", "error") for case in report) != (expected == "1"):
                    continue
                result[platform] = report
            except (OSError, UnicodeError, subprocess.TimeoutExpired, EvidenceError):
                continue
    # Recheck after all downloads: a concurrently started rerun invalidates the
    # entire snapshot review rather than mixing attempts under the same run ID.
    try:
        latest = run(["gh", "api", endpoint], capture_output=True, timeout=30, check=False)
        if latest.returncode:
            raise EvidenceError("snapshot attempt recheck unavailable")
        current = json.loads(latest.stdout)
        if (current.get("id"), current.get("head_sha"), current.get("run_attempt")) != (run_id, sha, attempt):
            raise EvidenceError("snapshot attempt changed during review")
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError, TypeError) as exc:
        raise EvidenceError("snapshot attempt recheck unavailable") from exc
    return result
