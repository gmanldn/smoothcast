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
   ticket implementation from the owner checkout. Four concurrent CLI workers
   pass different `start --worker-slot 1`..`4` to prefer independent scopes;
   that is advisory, and live claims plus an explicit issue or `--files` win.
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
5. Once the PR is merged, record the handover with `agent.py finish`. Close an
   issue only with demonstrated acceptance evidence; a merged PR alone is not
   acceptance. Keep real-device checks in #208.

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
python3 scripts/agent.py reconcile --limit 10 --check-tests
python3 scripts/agent.py reconcile 123 --tested-sha FULL_TESTED_SHA
# Review the checklist; --close also verifies every named JUnit case.
python3 scripts/agent.py reconcile 123 --tested-sha FULL_TESTED_SHA --close \
  --verification "tests/test_feature.py::test_case passed; relevant JUnit reviewed"
```

The default sweep checks current develop or a recent verified ancestor.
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

### Single-writer integration lane (opt-in rollout, #2075)

The long-term queue separates parallel source work from serial version
allocation. The durable queue is open same-repository ticket PRs labelled
`sc-integration-ready`, not a transient workflow event. A label is an explicit
handoff of the ticket branch to the designated integration coordinator. The
author must stop shipping that branch and disable any existing auto-merge
request first. Never label somebody else's live work without their agreement.
Owner-driven release PRs and fork PRs are excluded.

Run from one trusted, dedicated, clean SmoothCast coordinator clone (Git 2.38+
and authenticated GitHub CLI), using the current develop implementation:

```sh
gh label create sc-integration-ready --description "Explicit handoff to the serial integration worker" --color 1D76DB
# Review the PR, confirm no active owner is writing it, then opt in:
gh pr edit PR_NUMBER --add-label sc-integration-ready
python3 scripts/ci/integration_queue.py
python3 scripts/ci/integration_queue.py --apply --watch
```

The default is a dry run (creates only local, unreferenced Git objects). One
designated process polls the queue every five seconds, processes bounded
batches oldest first and locks the common Git directory so overlapping
workers in the same clone cannot allocate concurrently. The OS releases the
lock on exit. Do not run independent coordinators on different clones or
hosts; global safety still depends on strict server-side freshness checks.
The worker never checks out or executes candidate code. It merges source
trees using Git objects, drops only an exactly verified generated allocation
tail, preserves original source ancestry, generates the next PATCH from the
current develop tip and validates it. Publication uses the exact old head
as a force-with-lease fence, then normal PR merge rules. It waits at a
prepared head while merge eligibility is pending and skips genuine conflicts.
There is no direct develop push, admin merge or automatic main promotion.

Once the designated worker and label exist, native agents can submit with
`python3 scripts/agent.py ship --queue --message "fix: concrete result"`
(or set `SC_INTEGRATION_QUEUE=1` in each worker's environment). The agent
performs its existing source checks, journals the exact source SHA before
pushing, creates or recovers its PR, journals the PR number, and labels it
for the coordinator. No agent-side PATCH or independent auto-merge is
requested. Exit 7 means delivery remains pending, not that the slice failed;
rerun ordinary `ship` or `finish` in the same worktree to reconcile it.
Recovery verifies the exact merged PR and source ancestry, fast-forwards
only the private worktree, and records the integrated SHA. Source-only
checks are not evidence that the integrated tree has passed tests.

During migration ordinary ship remains supported; do not mix independent
and queued shipping on the same ticket. Old manually handed-off allocated
PRs may have receipts referencing superseded allocation SHAs: preserve
those for manual reconciliation. Service activation and strict server-side
branch rule verification remain follow-up work in #2075. The queue does
not replace required GitHub branch rules.

Research: [GitHub merge queues](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue),
[Git explicit force-with-lease](https://git-scm.com/docs/git-push),
[Actions concurrency](https://docs.github.com/en/actions/concepts/workflows-and-actions/concurrency).
A native merge queue does not itself regenerate application version files;
using a durable PR queue avoids losing work when transient pending runs coalesce.

### Required integration identity

The PR identity check requires current develop ancestry, an exact source-bound
PATCH and a non-regressing committer timestamp; the owner enables
**Fresh develop and release identity** as a strict required check with no
ordinary bypass. Full SHA is immutable identity, and ties within one UTC second
are ordered by the strictly increasing PATCH.

MINOR and MAJOR remain owner-directed. Exact-SHA CI results qualify deployment;
they do not retroactively gate integration. Agents never push to `develop` or
`main`, tag, publish, force-update another branch, or rewrite a colleague's
ticket branch. `ship` may use `--force-with-lease` only on its own ticket branch
when rebasing an open PR onto current `develop`.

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
