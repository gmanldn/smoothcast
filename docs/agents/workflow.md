# SmoothCast agent workflow — ticket branches and automatic PR integration

**Authority:** [GitHub Issues](../ISSUES.md). Work in a private worktree on an
`sc/issue-N-*` branch with a PR to `develop`. Never check out, commit to or
push to `develop`.

`develop` is the only active development line; `main` is release-only.

## Granite 1 — mandatory for every change

Follow the [test-first quality contract](../GRANITE_1.md). Before implementation, state preserved behaviour and acceptance; add or identify executable tests. Before shipment, complete the PR test-impact and evidence declaration, including unverified checks and any intentional test replacement. The serial coordinator and exact-SHA qualification remain authoritative.

For new contributions, prepare the [structured test-impact declaration](../TEST_IMPACT.md)
against the final source-only head and its actual merge-base. Keep the
declaration in the PR body (not a commit containing its own SHA).
Run the optional preflight when a native checkout exists; hosted agents may
submit the same declaration for audit and explicitly record unverified tests.
The coordinator remains the sole integration authority. Do not invent passing
evidence to satisfy a declaration.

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
2. Keep the change small, stage **named files** and commit via
   `python3 scripts/agent.py ship --message "fix: concrete outcome (Refs #N)"`.
   **Lazy, risk-weighted CI**: skip optional checks that delay a coherent slice
   and report them UNVERIFIED; correctness, safety and mandatory integrity
   checks stay required. A reproduced baseline failure is recorded (with its
   test ID) but does not block unrelated integration; new or unclassified
   failures still do, and nothing red counts as acceptance. A failing check
   prints a bounded summary; full output stays private in
   `<git dir>/sc-agent-logs/` and is never committed.
   **Never `git stash`**: worktrees share one `refs/stash`. Use a temporary
   commit or `git diff > file` (hook-enforced, #3562).
3. `ship` pushes only the issue branch, creates or reuses its source-only PR,
   and labels it `sc-integration-ready`. Only the coordinator reconciles
   develop, allocates the PATCH, and requests an exact-head merge. A stopped
   coordinator leaves work queued; no classic fallback or independent merge.
   Preserve genuine conflicts and uncertain receipts for explicit recovery.
4. Resume a clean pending-delivery worktree before creating another. Recover
   its exact receipt after winning the claim; `finish` reconciles queued receipts; legacy unmerged
   receipts require explicit coordinator handoff. Never use `--fresh` to escape a conflict. Open same-repo
   `sc/issue-N-*` PRs to develop exclude automatic coding (even
   `--include-skipped`). Recover on the original host with `start N` or via
   serial integration. Recheck PR feed under the lease; ambiguous ownership
   stops work.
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

At the start/end of a cycle, spend one bounded pass reviewing the queue instead
of polling every job:

```sh
# Close every finished ticket (a --defer-close receipt whose source, acceptance
# and lease still hold) whose required tests passed in the green run.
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

Canonical SemVer lives in `src/version.py`; `scripts/ci/sync_pyproject.py`
mirrors it into packaging. Every ticket PR advances exactly one PATCH relative
to current develop; private work-in-progress commits allocate no public version
and source work never edits release metadata. `ship` rebases, runs optional
checks, then appends one version-only commit with subject
`chore(version): advance shipment PATCH [sc-auto-patch]`
(`scripts/ci/ship_patch.py:shipment_source`), bound to the preceding source SHA
by BUILD_ALLOCATION; same-PATCH candidates conflict, never merge silently.
Recover only a provably generated unmerged tail. Every slice gets a fresh PATCH. Never regenerate the tracked
changelog in a ticket PR; generate the journal with
`python3 scripts/ci/changelog.py --revision origin/develop`.

### Serial integration and required identity

See [release flow](../RELEASE_FLOW.md). Queue use is mandatory (#3910),
including fresh clones and outages. The old queue flag is inert and the
environment cannot select classic shipment. Source checks do not qualify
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
- The hosted GitHub connector follows the same branch → PR → merge path;
  connector code that updates `develop` directly must fail closed.

See [coordination](../COORDINATION.md), [testing](testing.md), and
[sandbox networking](sandbox-network.md) for detailed claim, check and
transport behavior.
