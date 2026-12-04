# SmoothCast agent workflow — ticket branches and automatic PR integration

**Authority:** [GitHub Issues](../ISSUES.md). Work in a private worktree on an
`sc/issue-N-*` branch with a PR to `develop`. Never check out, commit to or
push to `develop`.

`develop` is the only active development line; `main` is release-only.

## Start and work

1. `python3 scripts/agent.py start [ISSUE]` leases the specified or highest-ranked
   ready ticket (exclusive issue, advisory file scope), creates a private
   worktree from current `origin/develop` and writes a scoped brief. Use a unique `start --worker-slot N` (1–40) for
   preferentially disjoint scopes from the top 120 ready candidates. Fill spare
   slots with distinct overlapping known-scope tickets before idling, with at
   most one unknown-scope lane. Set a concrete advisory scope before editing. `agent.py fleet` previews all 40 slots.
   Workers share a 10-second ranking snapshot; claims, pending PRs and
   shipment fences stay live. Explicit issue or `--files` overrides slot advice.
   `start --files a,b` without an issue number claims only the best-ranked
   ticket with matching predicted paths. If none matches, it prints
   `start --new "title" --files a,b` and exits 3.
   Read-only `agent.py scope-check a,b` lists held and free paths, exiting 1
   for exclusive overlap (legacy/manual claims). Advisory work scopes never
   block different tickets. Docs and tests are shared. Definite contention retries only
   its assigned lane (up to three attempts); uncertain claims stop. Leases
   default to 30/45/60 minutes; `--ttl` permits 30–180.
2. Keep the change small, stage **named files** and commit via
   `python3 scripts/agent.py ship --message "fix: concrete outcome (Refs #N)"`.
   **Lazy, risk-weighted CI**: skip optional checks that delay a coherent slice
   and report them UNVERIFIED; correctness, safety and mandatory integrity
   checks stay required. A reproduced baseline failure is recorded (with its
   test ID) but does not block unrelated integration; new or unclassified
   failures still do, and nothing red counts as acceptance. A failing check
   prints a bounded summary; full output stays private in
   `<git dir>/sc-agent-logs/` and is never committed.
3. `ship` pushes only the issue branch, creates or reuses its PR, and requests
   automatic merge into `develop`, fenced to the exact reviewed head SHA. It never pushes `develop`. GitHub merges the
   PR when merge rules permit; otherwise the PR and worktree remain for recovery. A confirmed
   stale `develop` tip is retried in the same shipment (up to five attempts):
   reconcile the exact pending SHA first, recover only generated metadata,
   rebase source and allocate the next PATCH. A current PR waiting for checks
   retains its exact head. Genuine source conflicts or uncertain ancestry stop
   with the worktree preserved; rerun `ship` after resolving the blocker.
4. On ticket pickup, a clean managed worktree with a pending delivery receipt
   takes precedence over a new branch. `start` retains its receipt and uses
   the current coordinator to resume delivery after winning the lease. `finish`
   also refreshes a stale pending PATCH through `ship`. A blocked retry keeps
   the original worktree and PR; never use `--fresh` to escape a version conflict.
   Open same-repository `sc/issue-N-*` PRs to develop are excluded from automatic
   coding, including `--include-skipped`. Fleet reports pending delivery; recover
   on the original host with explicit `start N` or the serial integration lane.
   The PR feed is rechecked under the lease; ambiguous ownership stops work.
5. Once the PR is merged, record the handover with `agent.py finish`. Close an
   issue only with demonstrated acceptance evidence; a merged PR alone is not
   acceptance. Keep real-device checks in #208.

## Fleet operating contract

One numbered slot per session; a successful `start` claim is permission to edit;
never duplicate merged or pending work; stop on uncertain ownership. Full
contract: [COORDINATION](../COORDINATION.md#fleet-operating-contract).

## Lazy test-to-close reconciliation

Keep coding while tests run; never hold leases just to poll CI. The qualification
workflow runs a bounded automatic closure sweep against the previous completed
`test` tip in parallel with the next full qualification. It never equates a
merged PR, a PATCH identity-only check or a red run with acceptance. With no
new qualifying push, run `agent.py reconcile --close-tested --limit 30`
manually on a trusted host. Record full acceptance and named tests with
`finish --defer-close` rather than leaving finished work in the active backlog.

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
`chore(version): advance shipment PATCH [sc-auto-patch]`, generated by
`scripts/ci/ship_patch.py:shipment_source(old, source_SHA)` from the base
version file and the full SHA of the immediately preceding source commit. The
BUILD_ALLOCATION marker binds the increment to that source; concurrent
same-PATCH candidates conflict rather than merge silently. Recover only a
provably generated unmerged tail, rebase and reallocate. Every slice gets a
fresh PATCH, even for the same issue. Never regenerate the tracked
changelog in a ticket PR; generate the journal with
`python3 scripts/ci/changelog.py --revision origin/develop`.

### Serial integration and required identity

The single-writer integration lane and strict fresh-base release identity gate
are documented in the [release flow](../RELEASE_FLOW.md). Once a clone observes
a valid coordinator lease, `ship` keeps submitting source-only work even during
coordinator outages. Pending delivery is not a request to redo source or
allocate a PATCH. Use `SC_INTEGRATION_QUEUE=1` on new fleet clones if the
coordinator is configured but temporarily unavailable. Classic shipping is an
unenrolled fallback or explicit emergency override only.
New source-only submissions retain their exact committed source SHA even when
`develop` advances. Checks run against that source tree; integrated results
remain UNVERIFIED until qualified. The coordinator alone merges current
develop and allocates the PATCH. Previously published classic allocations
continue through legacy recovery, never masquerade as source-only receipts.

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
