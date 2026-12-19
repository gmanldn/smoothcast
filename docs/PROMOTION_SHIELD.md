# Legacy promotion shield — compatibility and retirement inventory (#3697, #7074)

> **Canonical system (#7065):** release candidates come from the runner snapshot cycle and only its `promote.py` cuts MINOR releases; the latch/`test` flow below is a supporting signal. See [canonical test system](CANONICAL_TEST_SYSTEM.md).

## Legacy latch and `test` branch inventory (13 Dec 2026)

The latch is not consulted by the `develop` ship or merge path. `tests/test_fast_gate_contract.py` proves the coordinator does not read promotion state, and that PATCH allocation uses only the source and SHA. These consumers still implement, report or verify the legacy qualification signal:

| Consumer | Reads or writes | Effect |
| --- | --- | --- |
| `.github/workflows/qualify-test.yml` | Reserves and reads promotion state before lanes; publishes latch status after a failed or incomplete run; releases state after a confirmed run. Its conclusion uses `--no-blocker-ticket`, so CI2 owns new `CI_BLOCKED` tickets. Reads and advances `test`. | Serialises legacy qualification and promotion to `test`. A hold stops this workflow's promotion attempt; it does not stop `develop` ship or merge. |
| `scripts/ci/promotion_state.py` | Owns durable `IDLE` / `RESERVED` / `LATCHED` state, recovery admission and an optional blocker callback. | State machine; it does not independently gate a Git operation. |
| `scripts/ci/promotion_github.py` | Reads and writes GitHub-backed state and status comments; its optional blocker publisher can create/update the single `CI_BLOCKED` issue. | The workflow keeps latch status visible while suppressing legacy blocker tickets; other callers retain the explicit publisher API for compatibility. |
| `scripts/ci/promotion_cycle.py` | Reads status and validates recovery/reopen requests. | Refuses unauthorised legacy recovery; reports the refusal and keeps the hold. |
| `scripts/ci/promote_test.py` | Reads `origin/test` and `refs/heads/test`, validates qualification-run identity and test-branch ancestry, and releases state after confirmation. | Moves only the legacy `test` promotion path; it does not write `develop` or `main`. |
| `scripts/ci/settled_candidate.py` | Reads `origin/test` as the lower boundary for candidate selection/publication. | Limits which settled develop prefix the legacy candidate helper considers. |
| `.github/workflows/develop-regressions.yml` | Reads `origin/test` when recording the promoted prefix. | Labels regression evidence relative to the legacy promoted commit. |
| `scripts/ci/pipeline_lag.py` | Reads `origin/test` timestamp and the `test..develop` distance. | Reports queue and pipeline lag only. |
| `scripts/ci/batch_certify.py`, `closure_evidence.py`, `lane_deadlines.py`, `replay_promotion_notices.py` | Read completed `qualify-test` workflow runs, artifacts or run identities. | Reuse test evidence, check issue-closure evidence, report deadlines and replay notices; none reserves promotion or advances a branch. |
| `scripts/ci/promotion_shadow.py` | Imports the legacy state and cycle modules with in-memory state. | Simulates decisions for diagnostics; does not publish state or change refs. |
| `scripts/ci/promote_release.py` | Reads `develop` and `main` version/tree identities only. | Checks whether verified develop content can be released to owner-controlled `main`; it does not read the latch or `test`. |

Owner direction to retire legacy CI was recorded on #7074 on 15 Dec 2026. CI2 is the only release-candidate authority. Before disabling `qualify-test.yml` or removing a branch ruleset, map every existing lane, test ID, artifact and consumer to its verified successor; keep unique obligations running and do not cancel admitted work. Preserve historical refs, owner-only main and exact-SHA safeguards. The remaining design below is legacy context, not new-agent policy.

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

## 2. Reuse (design, #7307; not yet wired)

Goal: a lane whose inputs are unchanged since an authenticated pass is not rerun, so a
red late in a run costs only the lanes that could have changed. Failures are never reused.

### Reuse key (decision, owner approved 14 Dec 2026: import-closure keys)
Python lanes first, keyed per test case by `result_cache.key_for` (test blob + import-closure
blobs) plus `context_fingerprint` (interpreter, lockfile, workflow, ffmpeg). Browser,
PyInstaller and native lanes are NOT reused until they have an equally exact input key; they
rerun in full. Whole-lane skips are never granted from a coarse key such as the branch or version.

### Findings and slice order (14 Dec 2026, first green run 49186549896)
`hosted_history.load` yields one row per hosted JOB, keyed on the run's head SHA, so it can only
prove "this exact SHA passed this lane". It cannot prove a per-test-case input key, so the import
closure key has no hosted evidence to compare against yet. Slices, each a small PR with tests:
1. Qualify Python lanes upload a per-case JUnit receipt (case id, outcome, complete) with a sha256;
   `read_hosted_case_receipt` already validates one against the collected case set.
2. `hosted_history` reads those receipts per run into per-case `HostedObservation` rows whose
   `input_key` is `result_cache.key_for(case, index_at_run_sha)`, never the head SHA.
3. Dry run: the run summary prints "would skip N of M cases" for the Python regression lane only.
4. Compare the dry run with real outcomes for several runs, then enable skipping for that lane.
5. Bisect-on-red (section 3) and the per-candidate latch follow, as separate workflow PRs.
Browser, PyInstaller and native lanes stay full runs until they have an exact input key.

### Evidence rule
A skip needs an `HostedObservation` from `hosted_history.load` (authentic qualify run, our repo,
`workflow_dispatch`, completed), passed through `reusable_hosted_observation` with a `verify`
that re-reads the job from the run service. `load` returning `None` means no reuse (fail closed).

### Threat cases (each needs a test before wiring)
1. Self-asserted artifact claims a pass: ignored; only run-service rows count.
2. Older green hidden by a later red or cancelled attempt: the later row shadows it, so no skip.
3. History truncated or API error: `None`, so run everything.
4. Same test, changed dependency (import closure, fixture, data file): key differs, so rerun.
5. Environment drift (Python, OS, ffmpeg, lock): `context_fingerprint` differs, so rerun.
6. Row older than 7 days, or from a fork or non-dispatch run: rejected.
7. Collected-case set differs from the receipt (a test added or deselected): rerun the lane.
8. Flaky pass: a lane that failed then passed on attempt N is reusable only if the final
   attempt passed completely; xfail, skip and incomplete never count as a pass.

### Rollout
a) Add a dry-run mode that only reports "would skip N of M" in the run summary and compare it
with the real outcomes for a few runs. b) Enable skipping for the Python regression lane only.
c) Keep the final verdict job requiring every lane green or verifiably reused, so reuse can
never turn a red into a pass. The `PASSES_TESTS` marker (section 4) still requires every
required lane passed or reused on that exact SHA.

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
