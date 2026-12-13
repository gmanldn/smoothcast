# Selective staging (cherry-pick) system (#4696)

Builds an isolated candidate **Git tree** from reviewed tickets without checkout, ref moves,
version allocation or device I/O. Tree object only; certification and publication stay with the
coordinator.

| Module | Role |
| --- | --- |
| `scripts/ci/selective_plan.py` | Pure plan: which tickets are selected, from receipts and ancestry |
| `scripts/ci/selective_receipt.py` | Receipt validation |
| `scripts/ci/selective_tree.py` | `build` (plan to tree) and `repair_tree` (one reviewed fix onto a pinned candidate) |

Guards (each has a test and a mutant): full 40-hex commit identities, commits only, source
integrated in reviewed develop, single-parent source, declared paths equal the Git delta,
stale-preimage and postimage fences, no `src/version.py` or changelog edits, complete
first-parent inventory, forged or stale plans refused, regular files only.

## Test layers

- Unit and regression: `tests/test_selective_plan.py`, `test_selective_receipt.py`,
  `test_selective_tree.py`, `test_candidate_repair_tree.py` (disposable real Git repos).
- Mutation: `python3 scripts/ci/selective_mutation.py` swaps each guard for a weaker one and
  re-runs those tests in-process. `tests/test_selective_mutation.py` fails if any mutant
  survives, so a new guard in `selective_tree.py` needs a mutant in `MUTANTS` and a test.
- End to end: the tests above use throwaway temp repos and assert the checkout, index and refs
  are untouched.
