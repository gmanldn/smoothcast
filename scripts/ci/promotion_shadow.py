#!/usr/bin/env python3
"""Read-only shadow replay of completed qualification runs (adoption evidence).

Replays real Actions jobs through the lane verdict, the promotion state machine
and the promotion decision, and prints per run what the new cycle WOULD do:
verdict, lane that would latch, SHA that would be promoted and any candidate.
It performs GitHub GET reads only; there is no write method to call.

    promotion_shadow.py [--repo OWNER/REPO] [--limit N] [--full-only]

A run whose conclusion is "success" but whose real lanes were skipped (a
plan-only run) proved nothing and is reported NOT promotable.
"""
from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass, field
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lane_deadlines as ld  # noqa: E402
import promotion_cycle as pc  # noqa: E402
import promotion_state as ps  # noqa: E402

REPOSITORY = "gmanldn/smoothcast"
WORKFLOW = "qualify-test.yml"
REQUIRED = ("regressions", "verify", "browser-journeys")
_PREFIX = (("Regressions", "regressions"), ("Verify", "verify"), ("Browser journeys", "browser-journeys"))
_ADVISORY = re.compile(r"advisory|non-blocking", re.I)
_PATH = re.compile(r"[A-Za-z0-9_./?=&%:\-]+\Z")
_PART = re.compile(r"^(MAJOR|MINOR|PATCH)\s*=\s*(\d+)\s*$", re.MULTILINE)


class _Memory:
    text = None

    def read(self):
        return self.text

    def write(self, text):
        self.text = text


@dataclass(frozen=True)
class Run:
    id: int
    sha: str
    conclusion: str
    jobs: list
    version: str
    previous_version: str
    previous_tip: str = ""


@dataclass
class Row:
    id: int
    sha: str
    conclusion: str
    verdict: str
    promotable: bool
    gate: str
    would_latch: Optional[str] = None
    failing: list = field(default_factory=list)
    would_promote: Optional[str] = None
    candidate: Optional[str] = None
    note: str = ""


def _lane(name: str) -> Optional[str]:
    for prefix, lane in _PREFIX:
        if name.startswith(prefix):
            return lane
    return None


def lane_results(jobs: list) -> dict:
    """lane -> (result, evidence_present); advisory jobs and skipped matrix legs never decide."""
    by_lane: dict[str, list[str]] = {}
    for item in jobs:
        lane = _lane(item["name"])
        if lane and not _ADVISORY.search(item["name"]):
            by_lane.setdefault(lane, []).append(item.get("conclusion") or "unfinished")
    out = {}
    for lane, results in by_lane.items():
        for bad in ("failure", "timed_out", "cancelled"):
            if bad in results:
                result = bad
                break
        else:
            result = "success" if "success" in results else "skipped"
        out[lane] = (result, "success" in results)
    return out


def _failing(jobs: list, lane: str) -> list:
    return sorted(j["name"] for j in jobs if _lane(j["name"]) == lane and not _ADVISORY.search(j["name"])
                  and j.get("conclusion") in ("failure", "timed_out", "cancelled"))


def shadow(runs: list) -> list:
    """Replay oldest to newest through one in-memory promotion state."""
    state = ps.PromotionState(_Memory(), ticket=lambda spec, existing: existing or 1)
    rows = []
    for run in runs:
        lanes = lane_results(run.jobs)
        verdict = ld.promotion_verdict(REQUIRED, lanes)
        row = Row(run.id, run.sha, run.conclusion, verdict, False, "")
        rows.append(row)
        if all(lanes.get(n, ("skipped",))[0] == "skipped" for n in REQUIRED):
            row.gate = "plan-only (no cycle)"
            row.note = (f"conclusion {run.conclusion!r} but every real lane was skipped: "
                        "NOT promotable" if run.conclusion == "success" else "no real lane ran")
            continue
        bad = [n for n in REQUIRED if ld.lane_verdict(*(lanes.get(n, (None, False)))) != ld.PASS]
        if bad:
            row.would_latch = bad[0]
            row.failing = _failing(run.jobs, bad[0])
        admitted = state.request(run.sha, run.version).admitted
        if not admitted:
            row.gate = "held by CI_BLOCKED"
            continue
        row.gate = "admitted"
        if verdict == ld.PASS:
            row.promotable = True
            row.would_promote = run.sha
            row.candidate = pc.decide(run.sha, run.version, run.previous_tip, run.previous_version).candidate
            state.release(run.sha)
        else:
            results = lanes.get(row.would_latch, (None,))[0]
            kind = ("test_failure" if verdict == ld.RED else
                    "timeout" if results == "timed_out" else
                    "cancelled" if results == "cancelled" else "missing_evidence")
            state.record_failure(run.sha, kind, row.would_latch)
            row.note = f"would latch CI_BLOCKED ({kind})"
    return rows


class ReadOnlyGithub:
    """GitHub reads only: the sole public method issues ``gh api -X GET``."""

    def __init__(self, runner: Optional[Callable[[list], str]] = None):
        self._runner = runner or self._gh

    @staticmethod
    def _gh(command: list) -> str:
        done = subprocess.run(command, capture_output=True, text=True, timeout=120)
        if done.returncode:
            raise RuntimeError(done.stderr.strip()[:200])
        return done.stdout

    def get(self, path: str):
        if not _PATH.fullmatch(path):
            raise ValueError("unsafe API path")
        return json.loads(self._runner(["gh", "api", "-X", "GET", path]) or "{}")


def _version(source: str) -> str:
    parts = {n: v for n, v in _PART.findall(source)}
    if set(parts) != {"MAJOR", "MINOR", "PATCH"}:
        raise ValueError("no MAJOR.MINOR.PATCH")
    return "{MAJOR}.{MINOR}.{PATCH}".format(**parts)


def collect(repo: str, get: Callable, limit: int = 10, full_only: bool = False) -> list:
    listed = get(f"repos/{repo}/actions/workflows/{WORKFLOW}/runs?per_page={limit}&status=completed")
    runs = []
    for item in reversed(listed["workflow_runs"]):
        sha = item["head_sha"]
        jobs = get(f"repos/{repo}/actions/runs/{item['id']}/jobs?per_page=100")["jobs"]
        if full_only and all(r[0] == "skipped" for r in lane_results(jobs).values()):
            continue
        parent = (get(f"repos/{repo}/commits/{sha}").get("parents") or [{}])[0].get("sha", "")
        read = lambda ref: _version(base64.b64decode(  # noqa: E731
            get(f"repos/{repo}/contents/src/version.py?ref={ref}")["content"]).decode())
        runs.append(Run(item["id"], sha, item.get("conclusion") or "", jobs, read(sha),
                        read(parent) if parent else read(sha), parent))
    return runs


def render(rows: list) -> str:
    head = ("run", "sha", "conclusion", "verdict", "gate", "would-latch", "would-promote", "candidate")
    table = [head] + [(str(r.id), r.sha[:12], r.conclusion, r.verdict, r.gate, r.would_latch or "-",
                       r.would_promote[:12] if r.would_promote else "-", r.candidate or "-") for r in rows]
    widths = [max(len(row[i]) for row in table) for i in range(len(head))]
    lines = ["  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in table]
    for r in rows:
        extra = "; ".join(x for x in (r.note, ("failing: " + ", ".join(r.failing)) if r.failing else "") if x)
        if extra:
            lines.append(f"  run {r.id}: {extra}")
    return "\n".join(lines)


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=REPOSITORY)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--full-only", action="store_true", help="skip plan-only runs")
    args = parser.parse_args(argv)
    print(render(shadow(collect(args.repo, ReadOnlyGithub().get, args.limit, args.full_only))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
