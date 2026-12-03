"""Bounded, fail-closed review of exact-run pytest JUnit artifacts.

A green workflow is necessary but not sufficient: every named acceptance
selector must actually match a passing case on each declared platform.
"""
from __future__ import annotations

from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import xml.etree.ElementTree as ET

PLATFORMS = {"linux": "ubuntu-24.04", "macos": "macos-15", "windows": "windows-2025"}
MAX_XML = 32 * 1024 * 1024
MAX_SELECTORS = 32
MAX_CASES = 100_000
_SHA = re.compile(r"[0-9a-f]{40}")
_FILE = re.compile(r"tests/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\.py")


class EvidenceError(RuntimeError):
    """Required evidence is missing, ambiguous or not passing."""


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
        for platform in platforms:
            cls = ".".join((module, *node[:-1])) if node else module
            name = node[-1] if node else ""
            matched = [
                (case_cls, case_name, status)
                for case_cls, case_name, status in reports.get(platform, [])
                if ((case_cls == cls or case_cls.startswith(cls + ".")) if not node else case_cls == cls)
                and (not name or case_name == name or ("[" not in name and case_name.startswith(name + "[")))
            ]
            if not matched:
                raise EvidenceError(f"{platform}: required selector missing: {module} {'::'.join(node)}")
            if any(status != "passed" for _, _, status in matched):
                raise EvidenceError(f"{platform}: required selector has failed, errored or skipped cases: "
                                    f"{module} {'::'.join(node)}")
            identities = {(case_cls, case_name) for case_cls, case_name, _ in matched}
            if len(identities) != len(matched):
                raise EvidenceError(f"{platform}: ambiguous duplicate testcase identity")
            totals.setdefault(platform, set()).update(identities)
    return "; ".join(f"{platform}: {len(totals[platform])} required cases passed"
                     for platform in PLATFORMS if platform in totals)


def fetch_reports(repository: str, sha: str, run_id: int, *, run=subprocess.run):
    """Download once into a private scratch directory from the selected run.

    All three exact-SHA artifacts must exist; no use of the private runner or
    stale cached reports. The caller independently validates run qualification.
    """
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise EvidenceError("invalid repository")
    if not _SHA.fullmatch(sha) or type(run_id) is not int or run_id <= 0:
        raise EvidenceError("invalid exact run identity")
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
