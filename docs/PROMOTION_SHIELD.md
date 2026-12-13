# Promotion shield (design, #3697)

> **Canonical system (#7065):** release candidates come from the runner snapshot cycle and only its `promote.py` cuts MINOR releases; the latch/`test` flow below is a supporting signal. See [canonical test system](CANONICAL_TEST_SYSTEM.md).

**Problem.** `develop` takes dozens of commits an hour and is often red, because the
cheap repository ratchets are not gated at merge. Qualification pins an immutable SHA,
but it pins the develop *tip*, so a single red ratchet anywhere in the range fails the
whole run, latches the gatekeeper (#6549), and the fix must land on a develop that has
already moved on. Result: `test` stalled ~5,700 commits behind.

**Principle.** Qualify a snapshot that is already known to be settled, never the tip;
never pay twice for a result that cannot have changed; never let a red lane stall the
branch for longer than the fix takes.

## 1. Settled snapshot (this change)
- `.github/workflows/static-ratchets.yml` runs `tests/static_ratchets.txt` (a few
  minutes) on every develop push. It never blocks a merge; it only produces a
  per-commit check run named `Static ratchets`.
- `scripts/ci/settled_candidate.py choose` walks first-parent develop newest-first,
  at most 12 probes, and returns the newest commit whose gate is `success`. A missing,
  queued or unreadable gate is never a pass. It prints `candidate=<sha>`.
- Qualification is dispatched at that commit, on an immutable
  `candidate/<version>-<sha12>` ref. Later develop commits cannot change what is tested;
  `test` still fast-forwards to a develop prefix, so no history is rewritten.

## 2. Reuse (next change)
Wire `scripts/ci/result_cache.py` (pass cache keyed by test blob + dependency blobs,
#2314) into each lane so a lane whose inputs are unchanged since its last pass is
skipped, and record the reuse in the run summary. Failures are never cached.

## 3. Pause, fix, resume without a latch on the tip
On red: rerun only the failed lanes once (infra retry); if still red, bisect the range
with `regression_attribution.first_bad` and promote the last good prefix. The red
commit is reported on #3697; the next candidate is chosen automatically once a later
commit passes the static gate. The latch becomes per-candidate, not global.

## 4. `<version>_PASSES_TESTS`
On a full pass, `promote_test.py` fast-forwards `test` and creates the marker ref
`<version>_PASSES_TESTS` (`settled_candidate.passes_ref`) at the qualified SHA. It is
created only after every required lane passed on that exact SHA, never for a red one.

## Safety
- `test` stays CI-owned and fast-forward only; no agent writes it.
- The strict verdict policy is unchanged by this document.
- Changes to `qualify-test.yml` are sensitive; each lands as its own small PR with
  tests in `tests/test_qualify_workflow_*.py` and `tests/test_settled_candidate.py`.
