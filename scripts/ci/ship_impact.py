"""Cheap ship-time test selection with durable deferral (#3271).

``agent.py ship`` runs compile + ruff on changed files and the tests nearest the
change (import distance 1, on top of its own name/ratchet/importer picks). Every
impacted test beyond that is written to the batch-certify ledger as ``deferred``
with the changed files, so ``batch_certify.py consume`` (run periodically, see
install_batch_certify_timer.py) certifies it later. A fail-closed ``full``
selection (conftest/pyproject change) defers the whole suite. Failures here are
reported as UNVERIFIED text, never silently dropped.
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import batch_certify as bc  # noqa: E402
import impact_select as imp  # noqa: E402


def _head(root: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True,
                          timeout=30, check=True).stdout.strip()


def extra_tests(changed: list[str], chosen: list[str], root: Path = imp.ROOT, sha: str | None = None,
                ledger: Path | None = None) -> tuple[list[str], str]:
    """Additional tests to run now, plus a one-line note. Defers (and records) everything else."""
    try:
        sel = imp.select(changed, root, imp.default_cache_path(root) if root == imp.ROOT else None, max_depth=1)
        near = [] if sel.full else [t for t in sel.tests if t not in chosen]
        owed = sorted(t for t in (sel.tests if sel.full else sel.deferred) if t not in chosen and t not in near)
        if owed:
            bc.record_deferral(sha or _head(root), owed, ledger, files=changed)
        note = f"impact: +{len(near)} nearby test(s); deferred {len(owed)} to batch certification" if owed else ""
        return near, note
    except Exception as exc:  # never break ship, never hide it either
        return [], f"impact selection UNVERIFIED ({type(exc).__name__}: {exc})"
