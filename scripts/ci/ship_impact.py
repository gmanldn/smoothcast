"""Cheap ship-time test selection with durable deferral (#3271).

``agent.py ship`` runs compile + ruff on changed files and the tests nearest the
change (import distance 1, on top of its own name/ratchet/importer picks). Every
impacted test beyond that is written to the batch-certify ledger as ``deferred``
with the changed files, so ``batch_certify.py consume`` (run periodically, see
install_batch_certify_timer.py) certifies it later. A fail-closed ``full``
selection (conftest/pyproject change) defers the whole suite. Failures here are
reported as UNVERIFIED text, never silently dropped.

A selected file whose complete key - the file, its transitive imports and the
local execution-context fingerprint - already holds a recorded pass is skipped as
reuse instead of re-run, and a passing step records its own files for the next
slice. An unindexed or broken graph runs everything. Reuse is the agent's local
fast lane: it is never a promotion receipt, and hosted qualification and batch
certification are unchanged (#4790).
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import batch_certify as bc
import fast_gate
import impact_select as imp
import result_cache as rc

RESULT_CACHE_NAME = "sc-result-cache.json"


def _shared_cache(root: Path):
    """The shared pass cache and impact index for *root*, or (None, None) when unindexed."""
    cache_path = imp.default_cache_path(root)
    if cache_path is None:
        return None, None
    return rc.ResultCache(cache_path.with_name(RESULT_CACHE_NAME)), imp.build_index(root, cache_path)


def reuse(chosen: list[str], root: Path = imp.ROOT) -> tuple[list[str], list[str], str]:
    """Split *chosen* into (already proven, still to run) plus a one-line note.

    A file is reusable only when its complete key - the file, its transitive import
    closure and the local execution-context fingerprint - already holds a recorded
    pass, so an unknown or broken graph, a changed dependency and any earlier red
    still run. This is the agent's local fast lane only: it never replaces hosted
    qualification, a promotion receipt or batch certification (#4790), and an
    unindexed tree fails open to a full run.
    """
    # Ring1 checks repository-wide and non-Python inputs that the import
    # index cannot prove unchanged (docs, workflow YAML, baselines, inventories).
    guards = set(fast_gate.EARLY_WARNING_TESTS)
    if not any(name not in guards for name in chosen):
        return [], list(chosen), ""
    cache, idx = _shared_cache(root)
    if cache is None or idx is None or idx.broken:
        return [], list(chosen), ""
    proven, run = [], []
    for name in chosen:
        (proven if name not in guards and cache.hit(name, idx) else run).append(name)
    if not proven:
        return [], run, ""
    return proven, run, (f"reuse: {len(proven)} of {len(chosen)} selected test file(s) already "
                         f"proven unchanged; running {len(run)}")


def record_passes(files: list[str], root: Path = imp.ROOT) -> int:
    """Remember *files* that just passed so the next slice can reuse them; returns the count."""
    tests = sorted({f for f in files if f.startswith("tests/") and f.endswith(".py")}
                   - set(fast_gate.EARLY_WARNING_TESTS))
    if not tests:
        return 0
    cache, idx = _shared_cache(root)
    if cache is None or idx is None or idx.broken:
        return 0
    for name in tests:
        cache.record(name, idx, True)
    cache.save()
    return sum(1 for name in tests if cache.hit(name, idx))


def receipted_check(cmd: list[str], timeout: int, run):
    """Run the same pytest command/permit with private, positive case evidence.

    Receipt absence or ambiguity cannot create cache credit. The ordinary exit
    status and output still determine the ship check, not this advisory cache.
    """
    files = [arg for arg in cmd if arg.startswith("tests/") and arg.endswith(".py")]
    if cmd[1:3] != ["-m", "pytest"] or not files:
        return run(cmd, timeout)
    with tempfile.TemporaryDirectory(prefix="sc-ship-receipt-") as tmp:
        report, receipt = Path(tmp) / "report.xml", Path(tmp) / "positive.json"
        wrapped = [*cmd[:3], "-p", "scripts.ci.receipt_plugin.case_receipt_plugin",
                   "--sc-positive-receipt", str(receipt), "--junitxml", str(report), *cmd[3:]]
        result, reason = run(wrapped, timeout)
        if result is not None and result.returncode == 0:
            try:
                result.sc_positive_files = bc.positive_cache_files(
                    report, files, result.stdout or "", receipt)
            except bc.Incomplete:
                result.sc_positive_files = []
        return result, reason


def positive_files(result, selected: list[str]) -> list[str]:
    """Only selected files with independently checked positive evidence are reusable."""
    if result is None or result.returncode != 0:
        return []
    proven = getattr(result, "sc_positive_files", ())
    return [name for name in selected if name in proven]


def _head(root: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True,
                          timeout=30, check=True).stdout.strip()


def pyproject_texts(root: Path) -> tuple[str | None, str | None]:
    """(pyproject.toml at the merge base with origin/develop, the checkout's file); None if unknown."""
    try:
        base = subprocess.run(["git", "merge-base", "HEAD", "origin/develop"], cwd=root, capture_output=True,
                              text=True, timeout=30).stdout.strip()
        old = subprocess.run(["git", "show", f"{base}:pyproject.toml"], cwd=root, capture_output=True,
                             text=True, timeout=30) if base else None
        new = (root / "pyproject.toml").read_text(encoding="utf-8")
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None, None
    return (old.stdout if old is not None and old.returncode == 0 else None), new


def extra_tests(changed: list[str], chosen: list[str], root: Path = imp.ROOT, sha: str | None = None,
                ledger: Path | None = None, texts: tuple[str | None, str | None] | None = None
                ) -> tuple[list[str], str]:
    """Additional tests to run now, plus a one-line note. Defers (and records) everything else.

    A provably config-only pyproject.toml edit is narrowed first (impact_select.narrow_pyproject),
    and the deferral records the narrowed paths so the batch certifier selects the same set.
    """
    try:
        if "pyproject.toml" in changed:
            changed = imp.narrow_pyproject(changed, *(texts or pyproject_texts(root)))
        sel = imp.select(changed, root, imp.default_cache_path(root) if root == imp.ROOT else None, max_depth=1)
        near = [] if sel.full else [t for t in sel.tests if t not in chosen]
        owed = sorted(t for t in (sel.tests if sel.full else sel.deferred) if t not in chosen and t not in near)
        if owed:
            bc.record_deferral(sha or _head(root), owed, ledger, files=changed)
        note = f"impact: +{len(near)} nearby test(s); deferred {len(owed)} to batch certification" if owed else ""
        return near, note
    except Exception as exc:  # never break ship, never hide it either
        return [], f"impact selection UNVERIFIED ({type(exc).__name__}: {exc})"


LAST_DEFER_ERROR = ""  # why the last defer_unverified returned None (shown by ship's abort message)


def defer_unverified(files: list[str], changed: list[str], *, issue: int | None = None,
                     root: Path = imp.ROOT, sha: str | None = None, ledger: Path | None = None) -> str | None:
    """Record ship-selected test files that could not run (permit wait or budget) for batch_certify.

    Returns the ledger id (short head SHA), or None when nothing could be recorded. The caller
    still reports the step as UNVERIFIED: a deferral is owed work, never a pass (#3539).
    """
    global LAST_DEFER_ERROR
    LAST_DEFER_ERROR = ""
    tests = sorted({f for f in files if f.startswith("tests/") and f.endswith(".py")})
    if not tests:
        LAST_DEFER_ERROR = "no test files in the selection"
        return None
    try:
        if "pyproject.toml" in changed:
            changed = imp.narrow_pyproject(changed, *pyproject_texts(root))
        head = sha or _head(root)
        bc.record_deferral(head, tests, ledger, files=changed, issue=issue, unverified=tests)
        return head[:12]
    except Exception as exc:  # noqa: BLE001 - the step is already UNVERIFIED; the caller says no ledger id
        LAST_DEFER_ERROR = f"{type(exc).__name__}: {exc}"
        return None
