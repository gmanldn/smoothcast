#!/usr/bin/env python3
"""Baseline-relative qualification verdict for ``promote_test.py`` (#3697).

``develop`` carries known-red tests, so a strict all-green rule can never
promote. A snapshot is instead *green* when every failing test id, per lane, is
already in the baseline recorded at the current ``test`` tip (no new failures).
The baseline only ever shrinks. Anything that is not an attributed test failure
still blocks: a crash, timeout, cancellation, missing lane, a failed job with no
JUnit, or a failed job whose JUnit lists no failing test. There is no free pass.

Everything here is pure: callers inject job conclusions and parsed JUnit.
Baseline file (``docs/test-baseline.json``), keyed by CI job name::

    {"schema": 1, "sha": "<promoted sha>", "lanes": {"<job>": ["<classname>::<name>", ...]}}
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import sys
from typing import Iterable, Mapping, Optional
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent))
from junit_profile import MAX_CASES, MAX_XML  # noqa: E402

BASELINE_PATH = "docs/test-baseline.json"
SCHEMA = 1
# Jobs whose JUnit is the evidence for the whole job. Only the Verify full-suite lanes emit JUnit; other jobs must simply pass.
REQUIRED_JOBS = tuple(f"Regressions / Regression suite ({os})"
                      for os in ("ubuntu-24.04", "macos-15", "windows-2025"))
# Aggregators fail only because another job failed; they never carry ids.
AGGREGATE_JOBS = ("Regressions / Exact-SHA regression verdict",)
# The workflow's own marker for an admitted run that wrote no promotion receipt:
# an infrastructure refusal, never a verdict about the snapshot (#4833).
INCOMPLETE_JOB = "Record incomplete qualification (no promotion)"
MACOS_NATIVE_JOB = REQUIRED_JOBS[1]
MACOS_ADVISORY_JOB = "Regressions / Native macOS advisory (2.7.0)"
BROWSER_SHARD_JOBS = tuple(f"Browser shard ({index})" for index in range(1, 9))
# These jobs are orchestration or nonblocking for baseline-relative staging.
# Browser/strict jobs are checked separately by the strict release verdict.
ADVISORY_JOBS = frozenset({
    "Plan qualification", "Close verified tickets (advisory)",
    "Browser journeys (advisory evidence)", "Browser journeys (release evidence)",
    # The aggregate browser gate remains authoritative for strict qualification.
    *BROWSER_SHARD_JOBS,
    "Strict release qualification verdict", "Promote test or record red",
    "Early portable rejection proof", "Dispatch recovery for definitively red candidate",
    INCOMPLETE_JOB, "Record qualification outcome",
    "Mark covered tickets tested", "Verify / Startup import budget (non-blocking)",
    MACOS_ADVISORY_JOB,
})


# Unlike baseline staging, release qualification requires these named jobs to
# have actually executed successfully; aggregate success cannot excuse a skip.
PACKAGE_JOBS = tuple("Regressions / Native artifact qualification (Linux, macOS, Windows and Wine) / " + name
                     for name in ("PyInstaller / Linux", "PyInstaller / macOS", "PyInstaller / Windows UCRT64",
                                  "Windows MSI / install repair uninstall", "Windows MSI / adverse conditions",
                                  "Windows MSI / A-B upgrade and downgrade rejection",
                                  "Windows MSI / Wine lifecycle (hosted Linux)"))
STRICT_RELEASE_JOBS = (*REQUIRED_JOBS, *AGGREGATE_JOBS, *PACKAGE_JOBS,
                       "Browser journeys (release evidence)", *BROWSER_SHARD_JOBS,
                       "Verify / Fake Cast reliability benchmark",
                       "Verify / Portable regressions (Python 3.10)",
                       "Verify / Portable regressions (Python 3.13)",
                       *(f"Verify / Setup contract ({os})" for os in
                         ("ubuntu-24.04", "macos-15", "windows-2025")),
                       *(f"Verify / Installed wheel contract ({os})" for os in
                         ("ubuntu-24.04", "macos-15", "windows-2025")))


def strict_required_failures(jobs: Mapping[str, Optional[str]], *,
                             macos_advisory: bool = False) -> list[str]:
    """Missing, skipped, unfinished and failing required jobs all block release."""
    return [f"{job}: {jobs.get(job) or 'missing/unfinished'}"
            for job in STRICT_RELEASE_JOBS
            if not (macos_advisory and job == MACOS_NATIVE_JOB)
            and jobs.get(job) != "success"]


def gating_jobs(jobs: Mapping[str, Optional[str]]) -> dict:
    """Exclude only named non-gates; unrecognised jobs remain fail-closed."""
    return {name: conclusion for name, conclusion in jobs.items() if name not in ADVISORY_JOBS}
_SUITE = re.compile(r"Regression suite \((.+)\)\Z")
# Verify's two full-suite lanes (verify.yml portable-tests) upload JUnit too.
_FOCUSED = "Verify / Focused behavioural contracts"
_PORTABLE = re.compile(r"Verify / Portable regressions \(Python (\d+\.\d+)\)\Z")
# Setup contract lanes upload JUnit even when red, so failures are attributed (#3763).
_SETUP = re.compile(r"Verify / Setup contract \((.+)\)\Z")
_SEARCH = "Verify / Search performance gates"
_FAILED = "failure"
_PASSING = ("success", "skipped")
MAX_IDS = 20_000

Baseline = dict[str, frozenset]


class BaselineError(ValueError):
    """The baseline or JUnit evidence is unreadable; never guessed around."""


@dataclass
class Verdict:
    ok: bool
    reasons: list = field(default_factory=list)   # why a snapshot is blocked
    new: dict = field(default_factory=dict)       # job -> sorted new failing ids
    failing: dict = field(default_factory=dict)   # job -> failing ids at this snapshot
    known_red: int = 0                            # failing ids excused by the baseline
    soft: list = field(default_factory=list)      # reasons that name no ticket scope (crash/no JUnit)


def artifact_name(job: str, sha: str) -> Optional[str]:
    """Upload name of a job's JUnit (develop-regressions.yml, verify.yml), or None."""
    if job == _FOCUSED:
        return f"verify-{sha}-focused-contracts"
    if job == _SEARCH:
        return f"verify-{sha}-search-performance"
    portable = _PORTABLE.match(job)
    if portable:
        return f"verify-{sha}-py{portable.group(1)}"
    setup = _SETUP.match(job)
    if setup:
        return f"verify-{sha}-setup-{setup.group(1)}"
    match = _SUITE.search(job)
    if not match:
        return None
    return f"regressions-{sha}-{match.group(1).lower().replace(' ', '-')}"


def junit_failures(raw: bytes) -> frozenset:
    """Failing/erroring ``classname::name`` ids from one JUnit document. Pure."""
    if len(raw) > MAX_XML or b"\0" in raw or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", raw, re.I):
        raise BaselineError("oversized or unsafe JUnit XML")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise BaselineError("unparseable JUnit XML") from exc
    if root.tag not in {"testsuite", "testsuites"}:
        raise BaselineError("unexpected JUnit root")
    ids, seen = set(), 0
    for case in root.iter("testcase"):
        seen += 1
        if seen > MAX_CASES:
            raise BaselineError("JUnit case budget exceeded")
        if case.find("failure") is not None or case.find("error") is not None:
            ids.add(f"{case.get('classname', '')}::{case.get('name', '')}")
    if not seen:
        raise BaselineError("empty JUnit report")
    return frozenset(ids)


def parse_baseline(text: Optional[str]) -> Optional[Baseline]:
    """Baseline lanes, or None when absent (which means strict). Pure."""
    if text is None:
        return None
    try:
        data = json.loads(text)
        lanes = data["lanes"]
        if data["schema"] != SCHEMA or not isinstance(lanes, dict):
            raise TypeError
        if sum(len(ids) for ids in lanes.values()) > MAX_IDS:
            raise BaselineError("baseline is implausibly large")
        return {str(job): frozenset(str(i) for i in ids) for job, ids in lanes.items()}
    except (ValueError, KeyError, TypeError) as exc:
        raise BaselineError("test baseline is unreadable") from exc


def render_baseline(sha: str, failing: Mapping[str, Iterable[str]]) -> str:
    """Deterministic file text for the failing sets of a promoted snapshot. Pure."""
    lanes = {job: sorted(ids) for job, ids in sorted(failing.items()) if ids}
    return json.dumps({"schema": SCHEMA, "sha": sha, "lanes": lanes}, indent=1, sort_keys=True) + "\n"


def widened(old: Baseline, new: Baseline) -> dict:
    """Ids in ``new`` that ``old`` did not excuse: the baseline may never grow. Pure."""
    return {job: sorted(ids - old.get(job, frozenset()))
            for job, ids in new.items() if ids - old.get(job, frozenset())}


def evaluate(jobs: Mapping[str, Optional[str]], junit: Mapping[str, Optional[frozenset]],
             baseline: Optional[Baseline], *, strict: bool = False,
             required: Iterable[str] = REQUIRED_JOBS,
             aggregate: Iterable[str] = AGGREGATE_JOBS,
             macos_advisory: bool = False) -> Verdict:
    """Is the snapshot green relative to the baseline at the test tip? Pure.

    ``jobs`` maps job name to its conclusion; ``junit`` maps job name to its
    failing ids, or None when that job has no readable JUnit.
    """
    jobs = gating_jobs(jobs)
    required = set(required)
    if macos_advisory:
        required.discard(MACOS_NATIVE_JOB)
        jobs.pop(MACOS_NATIVE_JOB, None)
    reasons, new, failing = [], {}, {}
    soft = []
    known = 0
    for job in sorted(required):
        if jobs.get(job) is None:
            reasons.append(f"required lane missing: {job}")
        elif jobs.get(job) == "skipped":
            reasons.append(f"required lane skipped: {job}")
    aggregators = set(aggregate)
    attributed = False
    for job, conclusion in sorted(jobs.items()):
        ids = junit.get(job)
        if ids:
            failing[job] = frozenset(ids)
        if conclusion in _PASSING or job in aggregators and conclusion == _FAILED:
            continue
        if conclusion != _FAILED:
            reasons.append(f"{job}: {conclusion or 'unfinished'} (not a test failure)")
        elif ids is None:
            reasons.append(f"{job}: failed with no JUnit evidence")
            soft.append(reasons[-1])
        elif not ids:
            reasons.append(f"{job}: failed but its JUnit lists no failing test (crash or setup)")
            soft.append(reasons[-1])
        else:
            attributed = True
            excused = (baseline or {}).get(job, frozenset())
            fresh = sorted(set(ids) - excused)
            known += len(ids) - len(fresh)
            if fresh:
                new[job] = fresh
    if any(jobs.get(job) == _FAILED for job in aggregators) and not attributed and not reasons:
        reasons.append("the regression verdict failed with no attributed test failure")
    # Successful suite jobs also need their receipts. A red sibling cannot
    # excuse a missing report or an inconsistent success conclusion.
    for job, conclusion in sorted(jobs.items()):
        if conclusion == "success" and artifact_name(job, "") is not None:
            if junit.get(job) is None:
                reasons.append(f"{job}: successful suite has no JUnit evidence")
            elif junit[job]:
                reasons.append(f"{job}: successful suite reports failing tests")
    if baseline is None and (new or failing):
        reasons.append("no baseline at the test tip: strict rule applies")
        new = new or {job: sorted(ids) for job, ids in failing.items()}
    if strict and failing:
        reasons.append("strict mode: any failing test blocks")
        new = new or {job: sorted(ids) for job, ids in failing.items()}
    if new:
        total = sum(len(ids) for ids in new.values())
        reasons.append(f"{total} new failing test id(s) not in the baseline")
    return Verdict(not reasons, reasons, new, failing, known, soft)
