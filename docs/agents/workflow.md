# SmoothCast agent workflow — ticket branches and automatic PR integration

**Authority:** [GitHub Issues](../ISSUES.md). Work only in a private
`sc/issue-N-*` worktree, PR to `develop`; never check out, commit or push
directly to it. `develop` is the only active development branch; `main` is owner-controlled release-only.

## Granite 1 — mandatory for every change

Follow [Granite 1](../GRANITE_1.md): state preserved behaviour, acceptance
and tests before coding. In the PR body, declare [structured test impact](../TEST_IMPACT.md),
evidence, unverified checks and intentional replacements, bound to the final
source-only head and actual merge-base (not a self-SHA commit). Native preflight
is optional; hosted agents mark unrun checks UNVERIFIED. Never invent evidence.
Only the coordinator integrates; exact-SHA qualification governs acceptance.

## Test rings

- **Ring1** gives fast feedback on every ticket: compile, lint, static ratchets
  and deterministic unit tests. Keep cheap assertions separate from expensive fixtures.
- **Ring2** runs affected integration and browser tests on hosted PRs. Move a
  heavy author check out of local ship only when its hosted PR coverage is wired.
  Use fakes at external boundaries and retain tests of actual browser and protocol behavior.
- **Ring3** qualifies one pinned snapshot at a time. Run independent shards in
  parallel and checkpoint results. Reuse passing evidence only when the applicable
  inputs are proven unchanged. Pending, skipped or incomplete checks do not prove acceptance.

## Start and work

1. `python3 scripts/agent.py start [ISSUE]` claims one ready ticket and creates
   a private worktree from current `origin/develop`. Use unique
   `start --worker-slot N` (1–40): disjoint scopes first, distinct overlapping
   tickets next, at most one unknown-scope lane. Set concrete advisory scope
   before editing. `agent.py fleet` previews slots. A shared 10-second ranking
   snapshot never replaces live claim, pending PR and shipment fences.
   Explicit issue or `--files` overrides advice; unmatched paths suggest
   `start --new "title" --files a,b` (exit 3).
   `agent.py scope-check a,b` is read-only; exit 1 means exclusive overlap.
   Legacy/manual exclusive locks are respected; advisory scopes never block
   distinct tickets. Retry definite contention in the assigned lane at most
   three times; stop on uncertainty. Work leases default 30/45/60 minutes;
   `--ttl` permits 30–180.
   Never set `SMOOTHCAST_PYTEST_PERMIT=0` except for nested runs; it bypasses the host-wide test permit (#3271).
2. Stage a small change's **named files** and ship via
   `python3 scripts/agent.py ship --message "fix: concrete outcome (Refs #N)"`.
   **Author tests at ship; broader tests centrally (owner, 2026-12-11, #5614)**:
   `ship` runs compile, ruff, mypy where gated, the static guards and the test
   files the author added or edited. Other selected tests are recorded for central
   certification and reported UNVERIFIED. If that debt cannot be recorded, ship
   stops before publishing the PR. Do not run broad pytest locally to compensate; `SC_SHIP_LOCAL_TESTS=1` opts in
   to the full selected suite for one invocation.
   **Lazy, risk-weighted CI**: defer optional checks as UNVERIFIED; retain mandatory
   correctness, safety and integrity checks. Record reproduced baseline failures
   by test ID; they do not block unrelated integration. New/unclassified reds
   block, and no red counts as acceptance. Failures print a bounded summary;
   full logs stay private in `<git dir>/sc-agent-logs/`.
   **Never `git stash`**: worktrees share one `refs/stash`. Use a temporary
   commit or `git diff > file` (hook-enforced, #3562).
3. `ship` pushes only the issue branch, creates or reuses its source-only PR,
   and labels it `sc-integration-ready`. Only the coordinator reconciles
   develop, allocates the PATCH, and requests an exact-head merge. If stopped,
   work stays queued; no classic fallback or independent merge.
   Preserve genuine conflicts and uncertain receipts for explicit recovery.
4. Resume clean pending work before creating another worktree. Recover exact
   receipts after winning the claim; `finish` reconciles queued receipts.
   Legacy unmerged receipts require coordinator handoff. Never use `--fresh`
   to escape conflict. Open same-repo `sc/issue-N-*` develop PRs exclude automatic
   coding (even `--include-skipped`); recover on the original host with `start N`
   or via serial integration. Recheck PRs under the lease; stop on ambiguity.
5. Once the PR is merged, record the handover with `agent.py finish`. Close an
   issue only with demonstrated acceptance evidence; a merged PR alone is not
   acceptance. Keep real-device checks in #208.

## Fleet operating contract

One numbered slot per session; a successful `start` claim is permission to edit;
never duplicate merged or pending work; stop on uncertain ownership. Full
contract: [COORDINATION](../COORDINATION.md#fleet-operating-contract).

## Lazy test-to-close reconciliation

Never hold leases to poll CI. Each qualification sweeps receipts against its
own snapshot (#3766): named tests passing on every platform close, despite
unrelated reds. Merged PRs and PATCH checks are not acceptance. On idle cycles use
`agent.py reconcile --close-tested --limit 30`.

- Partial implementation: normal `finish --next "specific remaining work"`.
- Fully implemented and acceptance already tested: `finish --close` with
  actual passing commands/results, checklist and `--next none`.
- Fully implemented, **only automated tests remain**: use
  `finish --defer-close --next none --checklist "criteria and implementation" --tests "tests/test_feature.py::test_case"`
  with `--done` and honest `--verification`. The issue stays open, gains an
  owner-authored SHA-bound receipt and advisory awaiting-verification label;
  the lease is released. Do not queue missing features, hardware acceptance,
  native installer checks or owner decisions as if they only need CI.

Review once per cycle, not per job:

```sh
# Close eligible --defer-close receipts with passing required tests.
python3 scripts/agent.py reconcile --close-tested
python3 scripts/agent.py reconcile --limit 10 --check-tests
python3 scripts/agent.py reconcile 123 --tested-sha FULL_TESTED_SHA
# Review the checklist; --close also verifies every named JUnit case.
python3 scripts/agent.py reconcile 123 --tested-sha FULL_TESTED_SHA --close \
  --verification "tests/test_feature.py::test_case passed; relevant JUnit reviewed"
```

`--check-tests` verifies the named cases in the exact run's Linux, macOS and
Windows JUnit; missing, skipped or failed cases block closure. Sweep order, selector syntax and receipt invalidation:
[COORDINATION](../COORDINATION.md#reconciliation-details).


## Versions and changelog

Canonical SemVer: `src/version.py`; packaging mirror: `scripts/ci/sync_pyproject.py`.
Only the serial coordinator allocates one PATCH per integrated ticket, relative
to current develop; private work and source PRs never edit release metadata.
The generated version-only commit (`chore(version): advance shipment PATCH [sc-auto-patch]`)
is bound by BUILD_ALLOCATION to its preceding source SHA
(`scripts/ci/ship_patch.py:shipment_source`). Same-PATCH candidates conflict;
recover only provably generated unmerged tails. Never regenerate the tracked
changelog in ticket PRs; journal: `python3 scripts/ci/changelog.py --revision origin/develop`.

### Serial integration and required identity

See [release flow](../RELEASE_FLOW.md). Queue use is mandatory (#3910),
including fresh clones and outages. The old queue flag is inert; environment cannot select classic shipment. Source checks do not qualify
the integrated tree. Preserve old unmerged allocated receipts for explicit
coordinator handoff; never reallocate them independently.

## Main — manual owner action only

`main` is release-only. No automatic `develop → main` promotion, tagging or
publishing happens from agent work; the owner promotes and tags manually.
**Never lose work**: keep branches, worktrees and delivery receipts until their
content is merged and accepted.

## Claims, recovery and cleanup

- Structured issue-comment leases arbitrate duplicate tickets. New worktree
  claims use `phase=work` and advisory `scope=`, with empty exclusive `files=`
  for mixed-version compatibility. Explicit legacy file locks remain respected.
  Private commits and checks need no exclusive file lease; the exact-head PR
  merge and serial integration queue arbitrate actual publication. Assignees
  and `in-flight` labels are advisory.
- On resume, `start` prints a compact `Resume state` built from the newest
  durable comment: lease (free/held) and next action. A recorded SHA that is
  not on `develop` marks prior test evidence STALE — re-read the changed files
  and re-run; never trust green from an older tree.
- Keep the private worktree after failed pushes, PR failures, merge conflicts,
  uncertain outcomes or pending handovers. Never discard a delivery receipt
  without checking the remote branch and PR state.
- `python3 scripts/agent.py prune` removes only clean issue worktrees whose
  branch head is already merged into `origin/develop` and whose issue has no
  active claim. It preserves dirty, unmerged, leased, owner, Kilo, Claude and manual worktrees.
- Hosted connector: same branch → PR → merge path; direct `develop` updates
  must fail closed.

Details: [coordination](../COORDINATION.md), [testing](testing.md),
[sandbox networking](sandbox-network.md).
