"""Every curated reliability mutation must still apply to the current source (no mutation runs).

A drifted anchor makes the curated run report invalid evidence long after the change that moved it.
If this fails, re-anchor the mutation on the same invariant; never delete or weaken it.
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import reliability_mutations as rm  # noqa: E402


def test_every_mutation_anchor_matches_current_source():
    stale = []
    for mutation in rm.MUTATIONS:
        try:
            rm.mutated((ROOT / mutation.path).read_text(encoding="utf-8"), mutation)
        except (OSError, ValueError, SyntaxError) as exc:
            stale.append(f"{mutation.name} ({mutation.path}): {exc}")
    assert rm.MUTATIONS and not stale, "\n".join(stale)
