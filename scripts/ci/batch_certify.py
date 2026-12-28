#!/usr/bin/env python3
"""Certify many merged commits with ONE bounded test run (#2314).

    python3 scripts/ci/batch_certify.py run --base REF [--tip REF] [--shards N]
    python3 scripts/ci/batch_certify.py status SHA
    python3 scripts/ci/batch_certify.py certified-pointer [--bootstrap SHA] [--push]   # dry run unless --push

Takes the commits merged since ``--base``, unions every test their changes can
reach (impact_select, full depth, fail-closed), drops tests whose (test blob +
dependency blobs) key already passed (result_cache), and runs the rest once in a
few shards under the host-wide process budget. Verdict per commit goes to a
durable ledger (``<git common dir>/sc-certify-ledger.json``): ``certified`` with
the exact tip SHA the tests ran at, ``failed`` for the commit a bisect blames,
``blocked-by-<sha>`` after it, ``unverified`` when the budget or time ran out,
``deferred`` for work a cheap ship check handed over. A quarantined test (live
tests/quarantine.json entry) is reported but does not fail a commit. Nothing is
skipped without the impact map; nothing red is cached.

    python3 scripts/ci/batch_certify.py reconcile-hosted [--runs N] [--dry-run]

drains deferrals from HOSTED evidence instead (#3766): no local pytest. A deferred
test file is discharged when a completed hosted qualify-test or Verify run at a
develop descendant of the deferred SHA reported it with at least one passed case
and no failed or errored case. Red, skipped-only and unreported files stay
deferred (UNVERIFIED, red ones annotated); a red at a descendant tip never blames
the deferred commit. An entry with nothing left is ``certified`` at that tip.
"""
from __future__ import annotations

import argparse
from collections import Counter
import concurrent.futures
from dataclasses import dataclass, field
import functools
import shutil
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import impact_select as imp  # noqa: E402
import process_budget  # noqa: E402
import regression_attribution as attrib  # noqa: E402
import result_cache as rc  # noqa: E402

ROOT = imp.ROOT
DEFAULT_SHARDS = 3
_NODE = re.compile(r"^(?:FAILED|ERROR|SUBFAILED\S*)\s.*?(\S+\.py(?:::\S+)?)")


class Incomplete(RuntimeError):
    """A shard hit the process budget or time limit: the batch is UNVERIFIED, never green."""


def shard(tests: list[str], n: int) -> list[list[str]]:
    n = max(1, min(n, len(tests)))
    return [tests[i::n] for i in range(n)] if tests else []


def failing_ids(output: str, chunk: list[str]) -> list[str]:
    ids = sorted({m.group(1) for line in output.splitlines() if (m := _NODE.match(line))})
    return ids


def positive_cache_files(report: Path, group: list[str], output: str, receipt: Path,
                         *, allow_red: bool = False) -> list[str]:
    """Cross-check actual collected case completion against JUnit evidence."""
    import closure_evidence as ce

    try:
        cases = ce.load_report(report)
        data = json.loads(receipt.read_text(encoding="utf-8"))
    except (ce.EvidenceError, OSError, ValueError) as exc:
        raise Incomplete("pytest lacks readable positive case evidence") from exc
    if (not isinstance(data, dict) or data.get("version") != 1
            or not isinstance(data.get("passed"), dict)):
        raise Incomplete("invalid positive receipt")
    claimed = data["passed"]
    if any(path not in group or type(count) is not int or count <= 0
           for path, count in claimed.items()):
        raise Incomplete("invalid positive file receipt")
    modules = {path[:-3].replace("/", "."): path for path in group}
    outcomes = {path: [] for path in group}
    seen = set()
    for cls, name, outcome in cases:
        matches = [path for module, path in modules.items()
                   if cls == module or cls.startswith(module + ".")]
        if len(matches) != 1 or (cls, name) in seen:
            raise Incomplete("ambiguous or unexpected JUnit case identity")
        seen.add((cls, name))
        outcomes[matches[0]].append(outcome)
    if not allow_red:
        if any(not values for values in outcomes.values()):
            raise Incomplete("JUnit lacks a selected test file")
        if any(value in ("failure", "error") for values in outcomes.values() for value in values):
            raise Incomplete("successful pytest exit contradicts JUnit outcomes")
    if re.search(r"\b[1-9][0-9]* deselected\b", output):
        return []
    for path, count in claimed.items():
        if outcomes[path] != ["passed"] * count:
            raise Incomplete("positive receipt contradicts JUnit outcomes")
    return [path for path in group if path in claimed]


def pytest_runner(root: Path = ROOT, shards: int = DEFAULT_SHARDS, timeout: float = 600.0,
                  wait: float = 600.0, files_per_run: int = 8):
    """Sharded pytest runner. ``timeout`` bounds each pytest process's execution only; the
    host-permit queue wait (``wait``) is separate and never spends test budget. Files run in
    small groups so each pass is reported through ``run.on_pass`` the moment it is known."""
    def run_shard(files: list[str]) -> str | None:
        pending = [files[k:k + files_per_run] for k in range(0, len(files), files_per_run)]
        while pending:
            group = pending.pop(0)
            with tempfile.TemporaryDirectory(prefix="sc-batch-junit-") as tmp:
                report = Path(tmp) / "results.xml"
                receipt = Path(tmp) / "positive.json"
                launcher = Path(__file__).resolve().with_name("batch_pytest_receipt.py")
                cmd = [sys.executable, str(launcher), str(receipt), "-q", "-p", "no:cacheprovider",
                       "--maxfail=0", "--junitxml", str(report), *group]
                res = process_budget.run_bounded(cmd, cwd=root, wait=wait, timeout=timeout, permit=run.permit)
                if res.status in ("timeout", "budget-wait"):
                    return f"{res.status}: {res.output[-200:]}"
                if res.status == "ok" and res.returncode == 0:
                    try:
                        proven = positive_cache_files(report, group, res.output, receipt)
                    except Incomplete as exc:
                        return str(exc)
                    if run.on_pass and proven:
                        run.on_pass(proven)
                    continue
                failed = failing_ids(res.output, group)
                if res.returncode != 1 or not failed:
                    return f"pytest incomplete (exit {res.returncode}): {res.output[-200:]}"
                if any(f.split("::")[0] not in group for f in failed):
                    return "pytest failure outside selected group"
                run.failures.extend(failed)
                bad = {f.split("::")[0] for f in failed}
                try:
                    proven = set(positive_cache_files(report, group, res.output, receipt, allow_red=True)) - bad
                except Incomplete:
                    proven = set()
                if run.on_pass and proven:
                    run.on_pass(sorted(proven))
                # Only rerun siblings without complete positive evidence.
                pending[:0] = [[t] for t in group if t not in bad and t not in proven]
        return None

    def run(tests: list[str]) -> list[str]:
        run.failures = []
        # Size to the permits this host can actually grant (1 slot -> 1 shard), take them once,
        # and hold them for the whole batch so shards never queue behind each other.
        width = max(1, min(shards, process_budget.default_slots()))
        chunks = shard(tests, width)
        if not chunks:
            return []
        try:
            run.permit = process_budget.acquire(None, wait, weight=len(chunks))
        except process_budget.BudgetWaitExceeded as exc:
            raise Incomplete(f"budget-wait: {exc}") from exc
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(chunks)) as pool:
                reasons = [r for r in pool.map(run_shard, chunks) if r]
        finally:
            run.permit.release()
            run.permit = None
        if reasons:  # progress was already checkpointed; the verdict is never green
            raise Incomplete(reasons[0])
        return sorted(set(run.failures))
    run.on_pass = None
    run.permit = None
    run.failures = []
    run.checkpoint = True
    return run


def worktree_fails_at(root: Path = ROOT, runner_for: Callable[[Path], Callable[[list[str]], list[str]]] | None = None
                      ) -> Callable[[str, list[str]], bool]:
    """Predicate for first_bad: do the failing tests still fail in a detached worktree at *sha*?"""
    def fails(sha: str, failing: list[str]) -> bool:
        files = sorted({f.split("::")[0] for f in failing})
        with tempfile.TemporaryDirectory(prefix="sc-bisect-") as tmp:
            wt = Path(tmp) / "wt"
            subprocess.run(["git", "worktree", "add", "--detach", str(wt), sha], cwd=root,
                           capture_output=True, check=True, timeout=120)
            try:
                run = (runner_for or (lambda p: pytest_runner(p, 1)))(wt)
                return bool(run([f for f in files if (wt / f).exists()]))
            finally:
                subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=root,
                               capture_output=True, check=False, timeout=120)
    return fails


def ledger_path(root: Path = ROOT) -> Path | None:
    cache = imp.default_cache_path(root)
    return cache.with_name("sc-certify-ledger.json") if cache else None


def _load(path: Path | None, *, strict: bool = False) -> dict:
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or any(not isinstance(v, dict) for v in data.values()):
            raise ValueError("invalid verification ledger shape")
        return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        if strict:
            raise
        return {}


def _store(path: Path | None, updates: dict[str, dict]) -> None:
    def merge(data: dict) -> dict:
        out = {}
        for sha, entry in updates.items():
            previous = data.get(sha, {})
            if entry["verdict"] == previous.get("verdict") == "deferred":
                entry = {**entry, "tests": sorted(set(entry["tests"]) | set(previous["tests"]))}
            out[sha] = entry
        return out
    _update(path, merge)


LEDGER_LOCK_SECONDS = 90


def _update(path: Path | None, change: Callable[[dict], dict]) -> dict:
    """Apply ``change(current ledger) -> {sha: entry}`` under the ledger lock; returns the updates."""
    if path is None:
        return {}
    # Worktrees share this ledger. Serialize only the short read/merge/write,
    # never the expensive test run. The kernel releases the lock on crash.
    path.parent.mkdir(parents=True, exist_ok=True)
    # #8882: the ledger is tens of MB and every writer rewrites it, so writers on a
    # busy host queue well past a few seconds; giving up aborted the whole ship.
    with process_budget.acquire(slots=1, wait=LEDGER_LOCK_SECONDS, root=path.with_name(path.name + ".lock")):
        data = _load(path, strict=True)
        updates = change(data)
        if not updates:
            return {}
        data.update(updates)
        # Named temporary file avoids same-PID collisions between threads.
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=path.name + ".",
                                         suffix=".tmp", delete=False, encoding="utf-8") as handle:
            tmp = Path(handle.name)
            try:
                json.dump(data, handle, indent=1, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            except BaseException:
                handle.close()
                tmp.unlink(missing_ok=True)
                raise
        try:
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        return updates


def _update_unlocked(path: Path | None, change: Callable[[dict], dict],
                     skipped: set[str] | None = None) -> dict:
    """:func:`_update` for a slow ``change`` (git/gh per entry, #9614): it runs on an unlocked
    snapshot, and the lock covers only re-read, re-validate and write. ``change`` must decide each
    entry from that entry alone. A decision applies only if its entry is still what was judged;
    an entry changed or added meanwhile is left as written (named in *skipped*) for the next pass."""
    snapshot = _load(path, strict=True)
    planned = change(snapshot)

    def apply(data: dict) -> dict:
        if skipped is not None:
            skipped.update(sha for sha, entry in data.items() if snapshot.get(sha) != entry)
        return {sha: new for sha, new in planned.items() if sha in data and data[sha] == snapshot[sha]}
    return _update(path, apply) if planned or skipped is not None else {}


def record_deferral(sha: str, tests: list[str], ledger: Path | None = None, files: list[str] | None = None,
                    *, issue: int | None = None, unverified: list[str] | None = None) -> None:
    """Durable note that a cheap ship check left *tests* for the batch certifier.

    A second deferral for the same *sha* (impact-deferred importers, then files a ship
    could not run) is merged, never overwritten. *unverified* names the ship-selected files
    that were reported UNVERIFIED (#3539); *issue* lets a later red point at its ticket.
    """
    path = ledger or ledger_path()
    old = _load(path).get(sha)
    old = old if isinstance(old, dict) and old.get("verdict") == "deferred" else {}
    entry = {"verdict": "deferred", "tests": sorted(set(old.get("tests", [])) | set(tests)),
             "files": sorted(set(old.get("files", [])) | set(files or [])), "ts": old.get("ts") or int(time.time())}
    if issue or old.get("issue"):
        entry["issue"] = issue or old.get("issue")
    if unverified or old.get("unverified"):
        entry["unverified"] = sorted(set(old.get("unverified", [])) | set(unverified or []))
    _store(path, {sha: entry})


def board_lines(ledger: Path | None, now: float | None = None) -> list[str]:
    """Board summary: pending deferrals (consume is manual) and unresolved red results."""
    data = _load(ledger)
    now = time.time() if now is None else now
    pending = {k: v for k, v in data.items() if isinstance(v, dict) and v.get("verdict") == "deferred"}
    red = {k: v for k, v in data.items() if isinstance(v, dict)
           and (v.get("verdict") in ("suspect", "failed") or str(v.get("verdict", "")).startswith("blocked-by-"))}
    lines = []
    if pending:
        oldest = max(0.0, now - min(v.get("ts", now) for v in pending.values())) / 3600
        unverified = sum(1 for v in pending.values() if v.get("unverified"))
        red_hosted = sum(1 for v in pending.values() if (v.get("hosted") or {}).get("red"))
        lines.append(f"batch certification: {len(pending)} pending deferral(s), {unverified} with ship-UNVERIFIED "
                     f"files, {red_hosted} red in hosted CI, oldest {oldest:.1f}h; drained from hosted "
                     "evidence by: python3 scripts/ci/batch_certify.py reconcile-hosted")
    else:
        lines.append("batch certification: no pending deferrals")
    superseded = sum(1 for v in data.values() if isinstance(v, dict) and v.get("verdict") == "superseded")
    if superseded:
        lines.append(f"batch certification: {superseded} superseded (abandoned branch commits, not pending)")
    for sha, v in sorted(red.items(), key=lambda kv: kv[1].get("ts", 0), reverse=True)[:8]:
        where = f" #{v['issue']}" if v.get("issue") else ""
        tests = ", ".join(v.get("tests", [])[:3]) if isinstance(v.get("tests"), list) else ""
        lines.append(f"  {v['verdict'].upper()} {sha[:12]}{where}: {tests}")
    return lines


def pending_deferrals(ledger: Path | None) -> dict[str, dict]:
    return {k: v for k, v in _load(ledger).items() if isinstance(v, dict) and v.get("verdict") == "deferred"}


def stale_deferrals(ledger: Path | None, max_age: float) -> list[str]:
    now = time.time()
    return sorted(k for k, v in pending_deferrals(ledger).items() if now - v.get("ts", 0) > max_age)


def consume(*, repo: Path = ROOT, tip: str, ledger: Path | None, runner=None,
            cache: rc.ResultCache | None = None, fails_at=None) -> dict[str, dict]:
    """Certify every pending deferral in ONE batch at *tip* (the checkout in *repo*)."""
    pending = pending_deferrals(ledger)
    if not pending:
        return {}
    shas = sorted(pending, key=lambda k: pending[k].get("ts", 0))
    changed = {k: pending[k].get("files") or [] for k in shas}
    # A deferral with no recorded files cannot be mapped: fail closed to the whole suite.
    for k in shas:
        if not changed[k]:
            changed[k] = ["pyproject.toml"]
    out = certify(shas, changed, tip=tip, repo=repo, runner=runner, ledger=ledger, cache=cache,
                  fails_at=fails_at, owed={k: pending[k].get("unverified", []) for k in shas})
    keep = {s: {**v, **{k: pending[s][k] for k in ("issue", "unverified") if k in pending[s]}}
            for s, v in out.items() if s in pending}
    if keep:
        _store(ledger, keep)
    return {**out, **keep}


# ---------------------------------------------------------------- hosted evidence (#3766)

HOSTED_WORKFLOWS = ("qualify-test.yml", "verify.yml")
HOSTED_RUNS = 6  # newest completed runs per workflow; older ones add little and cost downloads
_HOSTED_ARTIFACT = re.compile(r"(?:regressions|verify)-([0-9a-f]{40})-[A-Za-z0-9_.-]+\Z")
_SHA40 = re.compile(r"[0-9a-f]{40}\Z")


@dataclass
class HostedRun:
    """One completed hosted run's per-module JUnit outcome counts at its exact head SHA."""
    run_id: int
    sha: str
    url: str
    modules: dict[str, Counter] = field(default_factory=dict)

    def status(self, test_file: str) -> str:
        """``pass`` (>=1 passed, nothing failed/errored), ``red``, or ``uncovered`` (absent or skipped only)."""
        module = test_file[:-3].replace("/", ".") if test_file.endswith(".py") else test_file
        seen = self.modules.get(module, Counter())
        if seen["failure"] or seen["error"]:
            return "red"
        return "pass" if seen["passed"] else "uncovered"


def hosted_run(run_id: int, sha: str, url: str, reports: list[list[tuple[str, str, str]]]) -> HostedRun:
    """Index outcome counts under every dotted prefix of each classname, so a test file's
    module (``tests.sub.test_x``) sees its own cases and its classes' cases in O(1)."""
    modules: dict[str, Counter] = {}
    for cases in reports:
        for cls, _name, outcome in cases:
            parts = cls.split(".")
            for end in range(1, len(parts) + 1):
                modules.setdefault(".".join(parts[:end]), Counter())[outcome] += 1
    return HostedRun(run_id, sha, url, modules)


def drain_entry(sha: str, entry: dict, runs: list[HostedRun], *, is_ancestor: Callable[[str, str], bool],
                exists: Callable[[str, str], bool], now: int) -> dict | None:
    """Pure: the replacement ledger entry for one deferral, or None when no hosted run applies.

    Only runs whose head descends from *sha* count. A file passing in any of them is
    discharged; a file absent from that tree was deleted and is no longer owed.
    """
    usable = [r for r in runs if is_ancestor(sha, r.sha)]
    if not usable:
        return None
    remaining = set(entry.get("tests") or [])
    before = len(remaining)
    red: set[str] = set()
    used: list[HostedRun] = []
    gone = 0
    for run in usable:
        hit = False
        for test in sorted(remaining):
            if not exists(run.sha, test):
                remaining.discard(test)
                gone += 1
                continue
            state = run.status(test)
            if state == "pass":
                remaining.discard(test)
                red.discard(test)
                hit = True
            elif state == "red":
                red.add(test)
        if hit:
            used.append(run)
    red &= remaining
    if len(remaining) == before:
        return None
    keep = {k: entry[k] for k in ("issue", "files", "ts") if k in entry}
    if not remaining:
        tip = used[0] if used else usable[0]
        return {**keep, "verdict": "certified", "tip": tip.sha, "ts": now, "source": "hosted",
                "tests": before - gone, "gone": gone, "runs": sorted({r.url for r in used})}
    out = {**keep, "verdict": "deferred", "tests": sorted(remaining),
           "hosted": {"drained": before - len(remaining), "red": sorted(red),
                      "runs": sorted({r.url for r in used} | set((entry.get("hosted") or {}).get("runs", [])))}}
    owed = sorted(set(entry.get("unverified") or []) & remaining)
    if owed:
        out["unverified"] = owed
    return out


_MAJOR_MARKER = re.compile(r"^[^#\n]*\bmark\.major_browser\b", re.M)
MAJOR_WAIVER = ("owes only MAJOR browser-journey files (marked pytest.mark.major_browser, #2354); "
                "those gate MAJOR releases only and are not part of develop certification")


def is_major_only(source: str | None) -> bool:
    """True when a test file's own source carries the major_browser marker (comments ignored)."""
    return bool(source and _MAJOR_MARKER.search(source))


def waive_major_only(entry: dict, is_major: Callable[[str], bool], tip: str, now: int) -> dict | None:
    """Pure: a certified replacement when a deferral owes ONLY major-gate files, else None."""
    owed = sorted(entry.get("tests") or [])
    if entry.get("verdict") != "deferred" or not owed or not all(is_major(t) for t in owed):
        return None
    keep = {k: entry[k] for k in ("issue", "files") if k in entry}
    return {**keep, "verdict": "certified", "tip": tip, "ts": now, "source": "major-gate-waiver",
            "waiver": MAJOR_WAIVER, "waived": owed, "tests": 0}


def reconcile_hosted(ledger: Path | None, runs: list[HostedRun], *, is_ancestor: Callable[[str, str], bool],
                     exists: Callable[[str, str], bool], dry_run: bool = False,
                     is_major: Callable[[str], bool] | None = None, waiver_tip: str = "",
                     skipped: set[str] | None = None) -> dict[str, dict]:
    """Drain every pending deferral against *runs*. Computed outside the ledger lock; an entry a
    ship wrote meanwhile is not overwritten (see :func:`_update_unlocked`)."""
    now = int(time.time())

    def change(data: dict) -> dict:
        out = {}
        for sha, entry in data.items():
            if not isinstance(entry, dict):
                continue
            verdict = entry.get("verdict")
            if verdict == "deferred":
                new = drain_entry(sha, entry, runs, is_ancestor=is_ancestor, exists=exists, now=now)
                if is_major is not None and (new is None or new["verdict"] == "deferred"):
                    new = waive_major_only({**entry, **(new or {}), "verdict": "deferred"}, is_major,
                                           waiver_tip, now) or new
            elif verdict == "suspect" and isinstance(entry.get("tests"), list) and entry["tests"]:
                owed = sorted({str(t).split("::")[0] for t in entry["tests"]})
                new = drain_entry(sha, {**entry, "tests": owed}, runs, is_ancestor=is_ancestor,
                                  exists=exists, now=now)
                new = {**new, "was": "suspect"} if new and new["verdict"] == "certified" else None
            elif verdict in ("suspect", "unverified") and not entry.get("tests"):
                new = {**{k: entry[k] for k in ("issue", "files", "ts") if k in entry},
                       "verdict": "deferred", "tests": [], "reopened_from": verdict}
            else:
                new = None
            if new is not None:
                out[sha] = new
        return out
    if dry_run:
        return change(_load(ledger))
    return _update_unlocked(ledger, change, skipped)


def supersede_orphans(ledger: Path | None, *, is_on_develop: Callable[[str], bool],
                      pr_state: Callable[[str], str | None], branch_gone: Callable[[str], bool],
                      now: int | None = None, skip: set[str] = frozenset()) -> dict[str, dict]:
    """Reclassify deferrals and suspects of abandoned branch commits as ``superseded`` (entry kept).

    Only a ``deferred`` or ``suspect`` entry that is NOT on develop, has no open pull request (``pr_state`` is
    ``merged``/``closed``, or unknown while the branch is gone) is touched. ``pr_state``
    returns ``open``, ``merged``, ``closed`` or None when unknown; an open PR always wins.
    A suspect whose PR merged stays: its code landed, so the red is not abandoned.
    *skip* names entries not yet reconciled this pass; they wait for the next one.
    """
    now = int(time.time()) if now is None else now

    def change(data: dict) -> dict:
        out = {}
        for sha, entry in data.items():
            was = entry.get("verdict") if isinstance(entry, dict) else None
            if sha in skip or was not in ("deferred", "suspect") or is_on_develop(sha):
                continue
            state = pr_state(sha)
            if state == "open" or (state == "merged" and was == "suspect") or not (state in ("merged", "closed") or (state is None and branch_gone(sha))):
                continue
            out[sha] = {**entry, "verdict": "superseded", "was": was, "superseded_ts": now}
        return out
    return _update_unlocked(ledger, change)


# ---------------------------------------------------------------- local run of uncovered files (F4b)

def cpu_pressure_ok(limit: float, path: Path = Path("/proc/pressure/cpu")) -> bool:
    """False while CPU pressure ``some avg10`` exceeds *limit*; True when PSI is unavailable."""
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("some "):
                fields = dict(p.split("=", 1) for p in line.split()[1:] if "=" in p)
                return float(fields.get("avg10", "0")) <= limit
    except (OSError, ValueError):
        return True
    return True


def uncovered_owed(data: dict, runs: list[HostedRun], *, exists: Callable[[str], bool],
                   is_major: Callable[[str], bool], is_on_develop: Callable[[str], bool]) -> list[str]:
    """Owed test files no hosted run reports (absent or skipped only), most-blocking first.

    Red-in-hosted files are not uncovered (they are real failures to fix), MAJOR-gate files
    are waived elsewhere, deleted files owe nothing, and off-develop entries are ignored.
    """
    blocked: Counter = Counter()
    for sha, entry in data.items():
        if isinstance(entry, dict) and entry.get("verdict") == "deferred" and is_on_develop(sha):
            for test in entry.get("tests") or []:
                blocked[test] += 1
    out = [t for t in blocked if exists(t) and not is_major(t)
           and all(r.status(t) == "uncovered" for r in runs)]
    return sorted(out, key=lambda t: (-blocked[t], t))


def discharge_local(ledger: Path | None, files: list[str], *, tip: str,
                    is_on_develop: Callable[[str], bool], now: int) -> dict[str, dict]:
    """Record that *files* passed locally at *tip*: drain them from every on-develop deferral and
    certify entries that owe nothing more. Entries that still owe files keep them."""
    done = set(files)

    def change(data: dict) -> dict:
        out = {}
        for sha, entry in data.items():
            if not (isinstance(entry, dict) and entry.get("verdict") == "deferred" and is_on_develop(sha)):
                continue
            owed = list(entry.get("tests") or [])
            hit = sorted(done & set(owed))
            if not hit:
                continue
            remaining = [t for t in owed if t not in done]
            keep = {k: entry[k] for k in ("issue", "files", "ts", "hosted") if k in entry}
            if remaining:
                out[sha] = {**keep, "verdict": "deferred", "tests": remaining,
                            "local": sorted(set(entry.get("local") or []) | set(hit))}
                owed_u = sorted(set(entry.get("unverified") or []) & set(remaining))
                if owed_u:
                    out[sha]["unverified"] = owed_u
            else:
                out[sha] = {**keep, "verdict": "certified", "tip": tip, "ts": now, "source": "local",
                            "tests": len(owed), "local": sorted(set(entry.get("local") or []) | set(hit))}
        return out
    return _update(ledger, change)


def run_local_uncovered(ledger: Path | None, owed: list[str], *, runner, tip: str,
                        is_on_develop: Callable[[str], bool], max_files: int, batch: int,
                        host_ok: Callable[[], bool], out: Callable[[str], None], now: int | None = None) -> dict:
    """Run at most *max_files* owed files in batches of *batch*, discharging each batch the moment
    it passes. An incomplete run never overwrites an entry; red files are reported, not recorded
    as a verdict. Skips entirely while the host is busy (the runner also takes the pytest permit)."""
    now = int(time.time()) if now is None else now
    todo = list(owed[:max(0, max_files)])
    result: dict = {"status": "ok", "passed": [], "red": [], "remaining": max(0, len(owed) - len(todo))}
    if not todo:
        out("local certification: nothing owed that hosted CI cannot cover")
        return result
    if not host_ok():
        out(f"local certification: host busy, skipped ({len(todo)} file(s) waiting)")
        return {**result, "status": "busy"}
    for start in range(0, len(todo), max(1, batch)):
        group = todo[start:start + max(1, batch)]
        got: list[str] = []
        if getattr(runner, "checkpoint", False):
            runner.on_pass = got.extend
        try:
            failing = runner(group)
        except Incomplete as exc:
            passed = sorted(set(got))
            if passed:
                discharge_local(ledger, passed, tip=tip, is_on_develop=is_on_develop, now=now)
                result["passed"] += passed
            out(f"local certification: incomplete ({str(exc)[:120]}); {len(result['passed'])} file(s) passed so far, "
                "entries unchanged beyond that")
            return {**result, "status": "incomplete"}
        bad = sorted({str(f).split("::")[0] for f in failing})
        passed = sorted(set(got) if getattr(runner, "checkpoint", False) else set(group) - set(bad))
        if passed:
            discharge_local(ledger, passed, tip=tip, is_on_develop=is_on_develop, now=now)
        result["passed"] += passed
        result["red"] += bad
        out(f"local certification: {start + len(group)}/{len(todo)} run; passed {len(passed)}"
            + (f"; RED {', '.join(bad)}" if bad else ""))
    return result


def ancestry(root: Path) -> Callable[[str, str], bool]:
    """``git merge-base --is-ancestor old new``, from one history walk per *new* instead of one process per pair.

    The walk skips the commit-graph, so its success proves every commit is readable. If it fails, or
    either name is not a full SHA, git answers each pair as before: a failed walk must never read as
    "nothing is on this tip", which would let every deferral be superseded.
    """
    @functools.lru_cache(maxsize=None)
    def reachable(tip: str) -> frozenset[str] | None:
        res = subprocess.run(["git", "-c", "core.commitGraph=false", "rev-list", tip], cwd=root,
                             capture_output=True, text=True, timeout=120)
        return frozenset(map(sys.intern, res.stdout.split())) if res.returncode == 0 else None

    @functools.lru_cache(maxsize=None)
    def is_ancestor(old: str, new: str) -> bool:
        history = reachable(new) if _SHA40.match(old) and _SHA40.match(new) else None
        if history is not None:
            return old in history
        return subprocess.run(["git", "merge-base", "--is-ancestor", old, new], cwd=root,
                              capture_output=True, timeout=60).returncode == 0
    return is_ancestor


def _local_cli(args) -> int:
    ledger = ledger_path()
    subprocess.run(["git", "fetch", "-q", "origin", "develop"], cwd=ROOT, timeout=300, check=False)
    tip = _git("rev-parse", "origin/develop").strip()
    cache = ledger.with_name("sc-hosted-evidence") if ledger else Path(tempfile.mkdtemp(prefix="sc-hosted-"))
    runs = fetch_hosted_runs(args.repo, cache, args.runs)
    if not runs:
        print("UNVERIFIED: no hosted JUnit evidence could be read; refusing to guess what is uncovered",
              file=sys.stderr)
        return 1
    sources: dict[str, bool] = {}

    def major(path: str) -> bool:
        if path not in sources:
            sources[path] = is_major_only(_show(f"{tip}:{path}"))
        return sources[path]
    tree = frozenset(_git("ls-tree", "-r", "--name-only", tip, "--", "tests").splitlines())

    is_ancestor = ancestry(ROOT)

    def on_develop(sha: str) -> bool:
        return is_ancestor(sha, tip)
    owed = uncovered_owed(_load(ledger), runs, exists=tree.__contains__, is_major=major, is_on_develop=on_develop)
    print(f"local certification: {len(owed)} uncovered file(s) owed; this pass runs at most {args.max_files}")
    if args.dry_run:
        for t in owed[:args.max_files]:
            print(f"  would run {t}")
        return 0
    with tempfile.TemporaryDirectory(prefix="sc-local-") as tmp:
        wt = Path(tmp) / "wt"
        subprocess.run(["git", "worktree", "add", "--detach", str(wt), tip], cwd=ROOT,
                       capture_output=True, check=True, timeout=120)
        try:
            res = run_local_uncovered(ledger, owed, runner=pytest_runner(wt, 1, args.timeout, args.wait,
                                                                        files_per_run=args.batch),
                                      tip=tip, is_on_develop=on_develop, max_files=args.max_files,
                                      batch=args.batch, host_ok=lambda: cpu_pressure_ok(args.max_cpu_psi),
                                      out=print)
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=ROOT,
                           capture_output=True, check=False, timeout=120)
    return 0 if res["status"] in ("ok", "busy") and not res["red"] else 1


def _gh_json(path: str):
    res = subprocess.run(["gh", "api", path], cwd=ROOT, capture_output=True, text=True, timeout=60)
    if res.returncode:
        return None
    try:
        return json.loads(res.stdout)
    except ValueError:
        return None


def fetch_hosted_runs(repo: str, cache: Path, limit: int = HOSTED_RUNS) -> list[HostedRun]:
    """Newest-first completed develop runs with exact-SHA JUnit; downloads are cached per run id.

    Only success/failure runs count (a cancelled run proves nothing). An unreadable or
    unsafe report is skipped, never guessed around: its files simply stay deferred.
    """
    import closure_evidence as ce  # bounded, safe JUnit reader

    out: list[HostedRun] = []
    cache.mkdir(parents=True, exist_ok=True)
    keep: set[str] = set()
    # Plan-only ticks (one per develop push) carry no JUnit: remember them, never re-ask.
    empty_path = cache / "no-evidence.json"
    try:
        empty = set(json.loads(empty_path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        empty = set()
    for workflow in HOSTED_WORKFLOWS:
        payload = _gh_json(f"repos/{repo}/actions/workflows/{workflow}/runs"
                           f"?branch=develop&status=completed&per_page=100")
        rows = payload.get("workflow_runs") if isinstance(payload, dict) else None
        taken = 0
        for row in rows or []:
            if taken >= limit:
                break
            if (not isinstance(row, dict) or type(row.get("id")) is not int
                    or row.get("conclusion") not in ("success", "failure")
                    or not _SHA40.match(str(row.get("head_sha"))) or row["id"] in empty):
                continue
            run_id, sha = row["id"], row["head_sha"]
            arts = _gh_json(f"repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100")
            if not isinstance(arts, dict) or not isinstance(arts.get("artifacts"), list):
                continue  # transient: ask again next time
            names = [a.get("name") for a in arts["artifacts"] if isinstance(a, dict)
                     and a.get("expired") is False and (m := _HOSTED_ARTIFACT.match(str(a.get("name"))))
                     and m.group(1) == sha]
            if not names:
                empty.add(run_id)
                continue
            taken += 1
            where = cache / str(run_id)
            keep.add(where.name)
            done = where / ".complete"
            if not done.exists():
                shutil.rmtree(where, ignore_errors=True)
                args = ["gh", "run", "download", str(run_id), "--repo", repo, "--dir", str(where)]
                for name in names:
                    args += ["--name", name]
                res = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=300)
                if res.returncode:
                    print(f"run {run_id}: artifact download failed; skipped", file=sys.stderr)
                    continue
                done.write_text("ok\n")
            reports = []
            for xml in sorted(where.rglob("*.xml")):
                try:
                    reports.append(ce.load_report(xml))
                except ce.EvidenceError as exc:
                    print(f"run {run_id}: {xml.parent.name}: {exc}; report skipped", file=sys.stderr)
            if reports:
                out.append(hosted_run(run_id, sha, row.get("html_url") or str(run_id), reports))
    try:
        empty_path.write_text(json.dumps(sorted(empty)[-2000:]), encoding="utf-8")
    except OSError:
        pass
    for stale in cache.iterdir():
        if stale.is_dir() and stale.name not in keep:
            shutil.rmtree(stale, ignore_errors=True)
    # Prefer the newest tested tree: it supersedes older evidence for the same file.
    return sorted(out, key=lambda r: r.run_id, reverse=True)


def _supersede_cli(ledger: Path | None, cache: Path, repo: str, on_develop: Callable[[str], bool],
                   skip: set[str]) -> int:
    """Wire :func:`supersede_orphans` to git and GitHub. Only terminal PR states are cached,
    so an open PR is re-asked, and an unreadable answer leaves the entry deferred."""
    path = cache / "pr-state.json"
    try:
        known = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}

    def pr_state(sha: str) -> str | None:
        if sha in known:
            return known[sha]
        rows = _gh_json(f"repos/{repo}/commits/{sha}/pulls")
        if not isinstance(rows, list):
            return None
        states = {("merged" if r.get("merged_at") else r.get("state")) for r in rows if isinstance(r, dict)}
        state = "open" if "open" in states else ("merged" if "merged" in states
                                                  else ("closed" if "closed" in states else None))
        if state in ("merged", "closed"):
            known[sha] = state
        return state

    def branch_gone(sha: str) -> bool:
        res = subprocess.run(["git", "branch", "-r", "--contains", sha], cwd=ROOT,
                             capture_output=True, text=True, timeout=60)
        return res.returncode == 0 and not res.stdout.strip()

    out = supersede_orphans(ledger, is_on_develop=on_develop, pr_state=pr_state, branch_gone=branch_gone,
                            skip=skip)
    try:
        path.write_text(json.dumps(known), encoding="utf-8")
    except OSError:
        pass
    return len(out)


def _reconcile_hosted_cli(args) -> int:
    ledger = ledger_path()
    if not any(isinstance(v, dict) and v.get("verdict") in ("deferred", "suspect", "unverified")
               for v in _load(ledger).values()):
        print("no pending deferrals or unverified entries")
        return 0
    subprocess.run(["git", "fetch", "-q", "origin", "develop"], cwd=ROOT, timeout=300, check=False)
    cache = ledger.with_name("sc-hosted-evidence") if ledger else Path(tempfile.mkdtemp(prefix="sc-hosted-"))
    runs = fetch_hosted_runs(args.repo, cache, args.runs)
    if not runs:
        # A stalled consumer must be visible (systemd marks the unit failed), never a quiet 0.
        print("UNVERIFIED: no hosted JUnit evidence could be read (gh unavailable or no completed "
              "qualification/Verify run with artifacts); deferrals unchanged", file=sys.stderr)
        return 1
    develop = _git("rev-parse", "origin/develop").strip()

    is_ancestor = ancestry(ROOT)

    def on_develop(sha: str) -> bool:
        return is_ancestor(sha, develop)

    def ancestor(old: str, new: str) -> bool:
        return on_develop(new) and is_ancestor(old, new)

    trees: dict[str, frozenset] = {}

    def exists(sha: str, path: str) -> bool:
        if sha not in trees:
            trees[sha] = frozenset(_git("ls-tree", "-r", "--name-only", sha, "--", "tests").splitlines())
        return path in trees[sha]
    sources: dict[str, bool] = {}

    def major(path: str) -> bool:
        if path not in sources:  # membership is read from the marker in the file at develop
            sources[path] = is_major_only(_show(f"{develop}:{path}"))
        return sources[path]
    skipped: set[str] = set()
    out = reconcile_hosted(ledger, runs, is_ancestor=ancestor, exists=exists, dry_run=args.dry_run,
                           is_major=major, waiver_tip=develop, skipped=skipped)
    if not args.dry_run:
        moved = _supersede_cli(ledger, cache, args.repo, on_develop, skipped)
        if moved:
            print(f"superseded {moved} deferral(s)/suspect(s) of abandoned branch commits (entries kept)")
    verb = "would update" if args.dry_run else "updated"
    certified = sorted(s for s, v in out.items() if v["verdict"] == "certified")
    print(f"hosted evidence: {len(runs)} run(s) " + " ".join(f"{r.run_id}@{r.sha[:12]}" for r in runs))
    print(f"{verb} {len(out)} deferral(s): {len(certified)} certified, "
          f"{sum(len(v.get('hosted', {}).get('red', [])) for v in out.values())} red file(s) kept deferred")
    left = {s: v for s, v in {**pending_deferrals(ledger), **out}.items() if v["verdict"] == "deferred"}
    owed = {t for v in left.values() for t in v.get("tests", [])}
    print(f"still UNVERIFIED: {len(left)} deferral(s) owing {len(owed)} distinct test file(s) "
          "with no hosted pass yet (newer than the last full qualification, red, or never reported)")
    return 0


def certify(commits: list[str], changed: dict[str, list[str]], *, tip: str, repo: Path = ROOT,
            runner: Callable[[list[str]], list[str]] | None = None, ledger: Path | None = None,
            cache: rc.ResultCache | None = None, fails_at: Callable[[str, list[str]], bool] | None = None,
            quarantine: Path = attrib.QUARANTINE, stamp_only: set[str] = frozenset(),
            owed: dict[str, list[str]] | None = None) -> dict[str, dict]:
    """Oldest-first *commits*; returns and records ``sha -> verdict`` entries.

    *owed* adds test files a commit must run whatever the selection says (files its ship
    left UNVERIFIED, #3539) that still exist at *tip*.
    """
    idx = imp.build_index(repo, imp.default_cache_path(repo) if repo == ROOT else None)
    cache = cache if cache is not None else rc.ResultCache(None)
    per: dict[str, list[str]] = {}
    # A batch typically contains many generated version stamps and repeat
    # edits to the same modules. Selection is a pure function of the
    # changed path set and stamp flag at this fixed index/snapshot.
    selections: dict[tuple[tuple[str, ...], bool], imp.Selection] = {}
    for sha in commits:
        paths = tuple(sorted(set(changed.get(sha, []))))
        key = (paths, sha in stamp_only)
        if key not in selections:
            selections[key] = imp.select(list(paths), repo, stamp_only=key[1], idx=idx)
        extra = [t for t in (owed or {}).get(sha, []) if (Path(repo) / t).is_file()]
        per[sha] = sorted(set(selections[key].tests) | set(extra))
    union = sorted({t for ts in per.values() for t in ts})
    todo = [t for t in union if not cache.hit(t, idx)]
    runner = runner or pytest_runner(repo)
    if getattr(runner, "checkpoint", False):
        lock = threading.Lock()

        def save_pass(files: list[str]) -> None:
            with lock:
                for t in files:
                    cache.record(t, idx, True)
                cache.save()
        runner.on_pass = save_pass
    now = int(time.time())
    base = {"tip": tip, "ts": now, "ran": len(todo), "cached": len(union) - len(todo),
            "selection_groups": len(selections)}
    try:
        failing = runner(todo) if todo else []
    except Incomplete as exc:
        reason = str(exc)[:200]
        def preserve(prior):
            out = {}
            for sha in commits:
                old = prior.get(sha)
                if isinstance(old, dict) and old.get("verdict") == "deferred":
                    out[sha] = {**old, "incomplete": {"tip": tip, "ts": now, "reason": reason}}
                elif isinstance(old, dict) and old.get("verdict") in ("suspect", "failed", "certified"):
                    continue
                else:
                    out[sha] = {**base, "verdict": "unverified", "reason": reason}
            return out
        return _update(ledger, preserve) if ledger is not None else preserve({})
    bad_files = {f.split("::")[0] for f in failing}
    for t in todo:
        if t in bad_files:
            cache.record(t, idx, False)
        elif not getattr(runner, "checkpoint", False):
            # Injected runners use the complete-result contract. The real
            # runner checkpoints only independently successful invocations.
            cache.record(t, idx, True)
    cache.save()
    new = attrib.new_failures(failing, quarantine)
    quarantined = [f for f in failing if f not in new]
    out: dict[str, dict] = {}
    if not new:
        out = {s: {**base, "verdict": "certified", "tests": len(per[s]), "quarantined": quarantined}
               for s in commits}
    else:
        culprit = attrib.first_bad(commits, lambda s: fails_at(s, new)) if fails_at else None
        seen = False
        for s in commits:
            if culprit is None:  # cannot attribute: suspect exactly the commits that reach a failing file
                hit = bad_files & set(per[s])
                out[s] = ({**base, "verdict": "suspect", "tests": sorted(new)} if hit
                          else {**base, "verdict": "certified", "tests": len(per[s]), "quarantined": quarantined})
            elif s == culprit:
                seen = True
                out[s] = {**base, "verdict": "failed", "tests": sorted(new)}
            else:
                out[s] = ({**base, "verdict": f"blocked-by-{culprit}"} if seen
                          else {**base, "verdict": "certified", "tests": len(per[s]), "quarantined": quarantined})
    _store(ledger, out)
    return out


POINTER_REF = "refs/heads/certified"
OWED_FROM_MARKER = "owed-from-cutoff-v1"   # the first develop commit containing this line is the cutoff
POINTER_WINDOW = 3000   # first-parent commits scanned; a base older than this is refused


@dataclass(frozen=True)
class PointerDecision:
    """Outcome of ``pointer_decision``: a target SHA to publish, or why not."""
    target: str | None
    reason: str
    blocked_by: str | None = None
    advance: int = 0          # commits the pointer would move forward
    unrecorded: int = 0       # commits in the advance with no ledger entry (nothing owed)


def introduced_map(history: list[str], parents: dict[str, list[str]]) -> dict[str, list[str]]:
    """Pure: for each first-parent commit, the side-branch commits its merge brought in.

    The ledger is keyed by the PR branch commits a ship ran on, which sit behind the
    merge commit on develop's first-parent line. Walking oldest first, a merge owns every
    ancestor not already owned by an earlier first-parent commit.
    """
    seen: set[str] = set()

    def closure(start: str) -> list[str]:
        out, stack = [], [start]
        while stack:
            sha = stack.pop()
            if sha in seen:
                continue
            seen.add(sha)
            out.append(sha)
            stack.extend(parents.get(sha, ()))
        return out
    owned: dict[str, list[str]] = {}
    for index, sha in enumerate(history):
        got = closure(sha)
        if index:
            owned[sha] = [c for c in got if c != sha]
    return owned


def pointer_decision(ledger: dict, history: list[str], base: str | None,
                     introduced: dict[str, list[str]] | None = None,
                     owed_from: str | None = None) -> PointerDecision:
    """Pure: the newest develop commit every commit up to which is certified or owes nothing.

    *history* is develop's first-parent list oldest first; *base* is the published
    pointer (or an explicit bootstrap). The result is strictly after *base*, never
    older, and stops before the first commit whose ledger verdict is anything but
    ``certified`` (deferred, suspect, failed, blocked-by-*, unverified): a deferral
    is only discharged once reconcile has turned its entry ``certified``. A commit with
    no entry at all owes nothing (ship ran its checks and recorded no deferral) EXCEPT from
    *owed_from* onward (the first develop commit carrying this rule, see ``owed_cutoff``):
    there, a commit with no record is owed and blocks the pointer. History before the
    cutoff is untouched, so no backlog appears.
    """
    if not base:
        return PointerDecision(None, "no pointer published; seed one with --bootstrap SHA")
    if base not in history:
        return PointerDecision(None, "pointer is not on develop's first-parent history; refusing")
    target, unrecorded, moved = None, 0, 0
    cut = history.index(owed_from) if owed_from in history else len(history)
    for index in range(history.index(base) + 1, len(history)):
        sha = history[index]
        keys = [sha, *(introduced or {}).get(sha, ())]
        found = [(k, ledger[k]) for k in keys if k in ledger]
        if not found and index >= cut:
            note = f"{sha[:12]} (no certification record)"
            if target is None:
                return PointerDecision(None, f"blocked by {note}", sha)
            return PointerDecision(target, f"advance {moved}; next blocked by {note}", sha, moved, unrecorded)
        bad = next(((k, e.get("verdict")) for k, e in found
                    if not isinstance(e, dict) or e.get("verdict") != "certified"), None)
        if bad is not None:
            note = f"{bad[0][:12]} ({bad[1]}) in {sha[:12]}" if bad[0] != sha else f"{sha[:12]} ({bad[1]})"
            if target is None:
                return PointerDecision(None, f"blocked by {note}", bad[0])
            return PointerDecision(target, f"advance {moved}; next blocked by {note}", bad[0], moved, unrecorded)
        moved += 1
        unrecorded += not found
        target = sha
    if target is None:
        return PointerDecision(None, "up to date")
    return PointerDecision(target, f"advance {moved}; reaches develop tip", None, moved, unrecorded)


def owed_cutoff(develop: str, history: list[str]) -> str | None:
    """The first first-parent develop commit that introduced ``OWED_FROM_MARKER``, or None.

    Derived from history (never a hand-written SHA): None until the change is on develop.
    """
    out = _git("log", "--first-parent", "-m", "--reverse", "--format=%H", "-S" + OWED_FROM_MARKER,
               develop, "--", "scripts/ci/batch_certify.py").split()
    return next((s for s in out if s in set(history)), None)


def pointer_lag(history: list[str], pointer: str | None, times: dict[str, float], now: float) -> dict | None:
    """Pure: commits the pointer trails develop by, its age, and the tip-to-pointer gap in hours."""
    if not pointer or pointer not in history or not history:
        return None
    behind = len(history) - 1 - history.index(pointer)
    stamp, tip_stamp = times.get(pointer), times.get(history[-1])
    return {"commits": behind,
            "age_h": None if stamp is None else max(0.0, now - stamp) / 3600,
            "gap_h": None if stamp is None or tip_stamp is None else max(0.0, tip_stamp - stamp) / 3600}


def pointer_lag_line(lag: dict | None) -> str:
    if lag is None:
        return "certified pointer: not published (installs would stay on their current build)"
    age = "?" if lag["age_h"] is None else f"{lag['age_h']:.1f}h"
    gap = "?" if lag["gap_h"] is None else f"{lag['gap_h']:.1f}h"
    return f"certified pointer: {lag['commits']} commit(s) behind develop, pointer {age} old, {gap} behind the tip"


def run_pointer(ledger: dict, history: list[str], remote_pointer: str | None, bootstrap: str | None,
                times: dict[str, float], *, push: bool, pusher: Callable[[str], None],
                now: float, out: Callable[[str], None] = print,
                introduced: dict[str, list[str]] | None = None, owed_from: str | None = None) -> int:
    """Decide, print, and publish only when *push* is set. Dry run (default) never writes."""
    base = remote_pointer or bootstrap
    decision = pointer_decision(ledger, history, base, introduced, owed_from)
    out(pointer_lag_line(pointer_lag(history, remote_pointer, times, now)))
    if decision.target is None:
        out(f"no advance: {decision.reason}")
        return 0 if decision.blocked_by or decision.reason == "up to date" else 1
    suffix = f", {decision.unrecorded} without a ledger entry" if decision.unrecorded else ""
    out(f"{'publish' if push else 'would publish'} {POINTER_REF} -> {decision.target} ({decision.reason}{suffix})")
    if push:
        pusher(decision.target)
    else:
        out("dry run: nothing written; pass --push to publish")
    return 0


def _pointer_cli(args) -> int:
    remote = _git("ls-remote", args.remote, POINTER_REF).split()
    pointer = remote[0] if remote else None
    history = _git("rev-list", "--first-parent", "--reverse", f"--max-count={POINTER_WINDOW}",
                   args.develop).split()
    stamps = dict(line.split() for line in _git("log", "--first-parent", f"--max-count={POINTER_WINDOW}",
                                                "--format=%H %ct", args.develop).splitlines())

    parents: dict[str, list[str]] = {}
    for line in _git("rev-list", "--parents", args.develop).splitlines():
        sha, *rest = line.split()
        parents[sha] = rest

    def pusher(sha: str) -> None:   # fast-forward only: git refuses a non-fast-forward ref update
        subprocess.run(["git", "push", args.remote, f"{sha}:{POINTER_REF}"], cwd=ROOT, check=True, timeout=120)
    return run_pointer(_load(ledger_path()), history, pointer, args.bootstrap,
                       {k: float(v) for k, v in stamps.items()}, push=args.push, pusher=pusher, now=time.time(),
                       introduced=introduced_map(history, parents), owed_from=owed_cutoff(args.develop, history))


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=120, check=True).stdout


def _show(spec: str) -> str | None:
    res = subprocess.run(["git", "show", spec], cwd=ROOT, capture_output=True, text=True, timeout=120)
    return res.stdout if res.returncode == 0 else None


def _consume_cli(args) -> int:
    ledger = ledger_path()
    if pending_deferrals(ledger):
        subprocess.run(["git", "fetch", "-q", "origin", "develop"], cwd=ROOT, timeout=300, check=False)
        tip = _git("rev-parse", "origin/develop").strip()
        with tempfile.TemporaryDirectory(prefix="sc-consume-") as tmp:
            wt = Path(tmp) / "wt"
            subprocess.run(["git", "worktree", "add", "--detach", str(wt), tip], cwd=ROOT,
                           capture_output=True, check=True, timeout=120)
            try:
                cache_path = imp.default_cache_path()
                cache = rc.ResultCache(cache_path.with_name("sc-result-cache.json") if cache_path else None)
                out = consume(repo=wt, tip=tip, ledger=ledger, cache=cache,
                              runner=pytest_runner(wt, args.shards, args.timeout, args.wait))
            finally:
                subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=ROOT,
                               capture_output=True, check=False, timeout=120)
        for sha, v in out.items():
            print(f"{sha[:12]} {v['verdict']}")
    still = stale_deferrals(ledger, args.max_age)
    if still:
        print(f"STALE deferrals (> {args.max_age:g}s): {', '.join(k[:12] for k in still)}", file=sys.stderr)
    return 1 if still else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--base", required=True)
    run.add_argument("--tip", default="HEAD")
    run.add_argument("--shards", type=int, default=DEFAULT_SHARDS)
    run.add_argument("--timeout", type=float, default=600.0, help="execution seconds per pytest process")
    run.add_argument("--wait", type=float, default=600.0, help="permit queue seconds (not test budget)")
    con = sub.add_parser("consume", help="certify every pending ship deferral at origin/develop")
    con.add_argument("--shards", type=int, default=DEFAULT_SHARDS)
    con.add_argument("--timeout", type=float, default=600.0)
    con.add_argument("--wait", type=float, default=600.0)
    con.add_argument("--max-age", type=float, default=7200.0, help="seconds before a deferral counts as stale")
    hosted = sub.add_parser("reconcile-hosted",
                            help="drain deferrals from hosted CI JUnit; never runs pytest locally")
    hosted.add_argument("--runs", type=int, default=HOSTED_RUNS, help="newest completed runs per workflow")
    hosted.add_argument("--repo", default="gmanldn/smoothcast")
    hosted.add_argument("--dry-run", action="store_true", help="report what would change; write nothing")
    ptr = sub.add_parser("certified-pointer",
                         help="compute (dry run by default) the forward-only certified develop pointer")
    ptr.add_argument("--develop", default="origin/develop")
    ptr.add_argument("--remote", default="origin")
    ptr.add_argument("--bootstrap", help="seed SHA when no pointer is published yet")
    ptr.add_argument("--push", action="store_true", help="publish refs/heads/certified (explicit; never timed)")
    loc = sub.add_parser("local-uncovered",
                         help="run only the owed files hosted CI never reports, in small bounded batches")
    loc.add_argument("--repo", default="gmanldn/smoothcast")
    loc.add_argument("--runs", type=int, default=HOSTED_RUNS)
    loc.add_argument("--max-files", type=int, default=6, help="files per invocation")
    loc.add_argument("--batch", type=int, default=2, help="files per pytest process")
    loc.add_argument("--timeout", type=float, default=600.0, help="execution seconds per pytest process")
    loc.add_argument("--wait", type=float, default=120.0, help="permit queue seconds (not test budget)")
    loc.add_argument("--max-cpu-psi", type=float, default=70.0,
                     help="skip the run while CPU pressure (/proc/pressure/cpu 'some avg10') exceeds this; "
                          "70 is the owner-chosen proposal (40 would skip on a busy host at 65-75)")
    loc.add_argument("--dry-run", action="store_true", help="list what would run; run nothing")
    st = sub.add_parser("status")
    st.add_argument("sha")
    args = parser.parse_args(argv)
    if args.cmd == "local-uncovered":
        return _local_cli(args)
    if args.cmd == "status":
        records = _load(ledger_path())
        matches = [args.sha] if args.sha in records else [k for k in records if k.startswith(args.sha)]
        if not args.sha or len(matches) != 1:
            print("ambiguous SHA prefix; use full SHA" if len(matches) > 1 else "no verdict")
            return 1
        entry = records[matches[0]]
        print(json.dumps({"sha": matches[0], **entry}))
        return 0 if entry["verdict"] == "certified" else 1
    if args.cmd == "certified-pointer":
        return _pointer_cli(args)
    if args.cmd == "consume":
        return _consume_cli(args)
    if args.cmd == "reconcile-hosted":
        return _reconcile_hosted_cli(args)
    tip = _git("rev-parse", args.tip).strip()
    if tip != _git("rev-parse", "HEAD").strip() or _git("status", "--porcelain").strip():
        print("UNVERIFIED: batch requires a clean checkout of the exact requested tip", file=sys.stderr)
        return 1
    commits = _git("rev-list", "--reverse", "--no-merges", f"{args.base}..{tip}").split()
    changed = {c: _git("diff-tree", "--no-commit-id", "--name-only", "-r", c).split() for c in commits}
    for c in commits:  # a provably config-only pyproject.toml edit is not a suite-wide change
        if "pyproject.toml" in changed[c]:
            changed[c] = imp.narrow_pyproject(changed[c], _show(f"{c}^:pyproject.toml"), _show(f"{c}:pyproject.toml"))
    stamps = {c for c in commits if imp.version_stamp_only(_git("show", "-U0", "--format=", c))}
    cache_path = imp.default_cache_path()
    cache = rc.ResultCache(cache_path.with_name("sc-result-cache.json") if cache_path else None)
    out = certify(commits, changed, tip=tip, runner=pytest_runner(ROOT, args.shards, args.timeout, args.wait), ledger=ledger_path(),
                  cache=cache, fails_at=worktree_fails_at(), stamp_only=stamps)
    for sha, v in out.items():
        print(f"{sha[:12]} {v['verdict']}")
    return 0 if all(v["verdict"] == "certified" for v in out.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
