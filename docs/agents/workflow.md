# SmoothCast agent workflow — ticket branches and automatic PR integration

**Authority:** [GitHub Issues](../ISSUES.md). `develop` is the only active development
branch and the only integration branch. Agents never check out, commit to, or
push to `develop`; every ticket gets a private worktree on its own
`sc/issue-N-*` branch and a PR targeting `develop`. `main` remains
owner-controlled.

## Start and work

1. `python3 scripts/agent.py start [ISSUE]` claims the highest-ranked ready
   ticket: it creates a ticket branch and private worktree from the latest
   `origin/develop`, writes a scoped brief and records the lease. Never run
   ticket implementation from the owner checkout. Up to twenty concurrent CLI
   workers pass different `start --worker-slot 1`..`20` to prefer independent
   scopes within the top 60 ready candidates. The fleet planner gives each
   independent primary its own ranked alternatives; alternatives spanning
   multiple primary scopes wait for a refreshed snapshot. Sparse plans share
   lanes and unknown scope never proves independence. The ranking gives a
   bounded bonus to sole remaining prerequisites. Run `agent.py fleet` once
   for all 20 recommendations, fallback queues, excluded and blocked tickets.
   This is advisory: live claims plus an explicit issue or `--files` win.
   `start --files a,b` without an issue number claims the best-ranked ready
   ticket whose predicted files intersect `a,b`; if none does it claims nothing,
   prints `start --new "title" --files a,b` and exits 3. It never takes an
   unrelated ticket and relabels it with your scope.
   Before claiming, `agent.py scope-check a,b` is a read-only preflight: it lists
   which paths are under another agent's live lease (ticket, holder, minutes
   left), the free ones, and ready tickets in the same directory lane; exit 1
   when any path is held. Docs and tests are shared, never reported as held.
   A definite contention retries only its assigned lane (at most 20 attempts);
   exhausted lanes refresh start, uncertain claims stop.
2. Keep the change small, stage **named files** and commit via
   `python3 scripts/agent.py ship --message "fix: concrete outcome (Refs #N)"`.
   **Lazy, risk-weighted CI**: skip optional checks that delay a coherent slice
   and report them UNVERIFIED; correctness, safety and mandatory integrity
   checks stay required. A reproduced baseline failure is recorded (with its
   test ID) but does not block unrelated integration; new or unclassified
   failures still do, and nothing red counts as acceptance. A failing check
   prints a bounded summary; full unredacted output stays private in
   `<git dir>/sc-agent-logs/` and is never committed.
3. `ship` pushes only the issue branch, creates or reuses its PR, and requests
   automatic merge into `develop`, fenced to the exact reviewed head SHA. It never pushes `develop`. GitHub merges the
   PR when repository merge rules permit; if checks or a conflict prevent
   immediate merge, the PR and worktree remain available for recovery. A confirmed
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
   on the original host with explicit `start N` (unique matching clean managed
   worktree) or the serial integration lane. The PR feed is rechecked under the
   lease before any new checkout; missing or ambiguous ownership stops work.
5. Once the PR is merged, record the handover with `agent.py finish`. Close an
   issue only with demonstrated acceptance evidence; a merged PR alone is not
   acceptance. Keep real-device checks in #208.

## Fleet operating contract

- Each CLI session keeps a unique numbered slot across cycles. Use `start`
  before reading broad context; a successful claim is the permission to edit.
- Read the generated brief and existing source/PR evidence; never redo a
  merged slice or duplicate a pending PR. Resume delivery first. If another
  worker owns the necessary path, pick an independent ticket instead of waiting.
- Narrow claimed production paths with `agent.py scope --files ...` once the
  actual edit set is known. Report dependencies and blockers in the issue;
  do not change another worker's branch, lease, or integration metadata.
- Use the live serial integration lane when available; never compete over
  version metadata manually. Finish with SHA, checks and specific remaining
  work; defer test-only closure and release before picking the next slot task.
- A shared-lane or unknown-scope recommendation is not proof of safety.
  On uncertain claims stop and resolve ownership; on definite contention
  choose the next assigned alternative or refresh the snapshot. Do not spin.

## Lazy test-to-close reconciliation

Keep coding while tests run; do not keep leases merely to poll CI.

- Partial implementation: normal `finish --next "specific remaining work"`.
- Fully implemented and acceptance already tested: `finish --close` with
  actual passing commands/results, checklist and `--next none`.
- Fully implemented, **only automated tests remain**: use
  `finish --defer-close --next none --checklist "criteria and implementation" --tests "tests/test_feature.py::test_case"`
  with `--done` and honest `--verification`. The issue stays open, gains an
  owner-authored SHA-bound receipt and advisory awaiting-verification label;
  the lease is released. Do not queue missing features, hardware acceptance,
  native installer checks or owner decisions as if they only need CI.

At the start/end of an engineering cycle, spend one bounded pass reviewing the
queue instead of repeatedly checking every job:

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

The default sweep checks current develop, then the `test` tip (always a fully
qualified commit from `qualify-test.yml`), then a recent verified ancestor.
Reconciliation checks the exact run's Linux, macOS and Windows JUnit files once
per sweep with `--check-tests` (mandatory with `--close`). Required selectors
are whitespace-separated pytest paths/node IDs; quote parameterised IDs if
needed. All three platforms are required by default; prefix a selector with
`linux:`, `macos:` or `windows:` only when acceptance explicitly permits that
platform restriction. Missing, skipped, ambiguous or failed cases prevent
closure. The reviewer still confirms the full acceptance checklist; the
command never infers feature completeness from CI alone. It requires a
successful public exact-SHA run containing the latest ticket commit. It rechecks under a short
lease before writing closure evidence. An edited issue, subsequent substantive
comment, newer ticket commit or another active claim invalidates the receipt.
If the label is missing, recent receipts or explicit issue numbers still work.
If a receipt is stale, review and issue a fresh one. If posting closure evidence
succeeds but closing fails, review the posted evidence and retry closure
manually rather than treating the issue as completed. Do not auto-close from
commit messages or use a private runner result as a public deployment verdict.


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
provably generated unmerged tail, rebase and reallocate. Every integrated slice
gets a fresh PATCH, even for the same issue. Never regenerate the tracked
changelog in a ticket PR; generate the journal with
`python3 scripts/ci/changelog.py --revision origin/develop`.

### Serial integration and required identity

An opt-in single-writer integration lane and the strict fresh-base release
identity gate are documented in the [release flow](../RELEASE_FLOW.md);
ordinary parallel `ship` remains the default.

## Main — manual owner action only

`main` is release-only. No automatic `develop → main` promotion, tagging or
publishing happens from agent work; the owner promotes and tags manually.
**Never lose work**: keep branches, worktrees and delivery receipts until their
content is merged and accepted.

## Claims, recovery and cleanup

- Structured issue-comment leases arbitrate duplicate tickets and overlapping
  production files. Assignees and `in-flight` labels are advisory.
- On resume, `start` prints a compact `Resume state` built from the newest
  durable comment: lease (free/held) and next action. A recorded SHA that is
  not on `develop` marks prior test evidence STALE — re-read the changed files
  and re-run; never trust green from an older tree.
- Keep the private worktree after failed pushes, PR creation failures, merge
  conflicts, uncertain outcomes or pending handovers. Never discard a delivery
  receipt without checking the remote branch and PR state.
- `python3 scripts/agent.py prune` removes only clean issue worktrees whose
  branch head is already merged into `origin/develop` and whose issue has no
  active claim. It preserves dirty, unmerged, leased, owner, Kilo, Claude and
  manual worktrees.
- The hosted GitHub connector must follow the same branch → PR → merge path.
  Connector code that attempts to update `develop` directly is retired and
  must fail closed.

See [coordination](../COORDINATION.md), [testing](testing.md), and
[sandbox networking](sandbox-network.md) for detailed claim, check and
transport behavior.
